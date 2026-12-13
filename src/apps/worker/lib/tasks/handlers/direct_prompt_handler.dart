import 'dart:developer' as developer;

import '../../contracts/worker_error.dart';
import '../../contracts/worker_task_request.dart';
import '../../contracts/worker_task_result.dart';
import '../../inference/llm/direct_answer_instruction.dart';
import '../../inference/llm/qwen_task_processor.dart';
import '../../inference/ocr/ocr_engine.dart';
import '../../runtime/admission_decision.dart';
import '../../runtime/checkpoint_manager.dart';
import '../../runtime/device_inference_plan.dart';
import '../../runtime/device_inference_policy_config.dart';
import '../../runtime/gemma_generation_output_limit.dart';
import '../../runtime/model_selection_policy.dart';
import '../../runtime/worker_pipeline_log.dart';
import '../../telemetry/worker_task_metrics.dart';
import 'task_handler.dart';

typedef DirectStageRunner = Future<GemmaStagePiece> Function(
  int stageIndex,
  String stagePrompt,
  int maxOutputTokens,
  GenerationSampling? sampling,
);

/// Sends portal intake to the on-device Gemma model (text and/or image).
class DirectPromptHandler implements TaskHandler {
  DirectPromptHandler({
    DeviceInferencePlan? plan,
    this.runStage,
  }) : plan = plan ?? DeviceInferencePlan.instance;

  final DeviceInferencePlan plan;

  /// Test double for the model call. Production uses [QwenTaskProcessor].
  final DirectStageRunner? runStage;
  @override
  String get capability => 'text.direct.v1';

  @override
  Future<WorkerTaskResult> handle({
    required WorkerTaskRequest request,
    required OcrEngine ocrEngine,
    required QwenTaskProcessor qwenProcessor,
    required String signingKey,
    required WorkerTaskMetrics metrics,
    bool Function()? isCancelled,
    String? assignmentId,
    int? fenceToken,
    Future<void> Function(ChunkCheckpointRecord record)? onChunkCheckpoint,
  }) async {
    if (isCancelled?.call() == true) {
      throw const WorkerError(
        code: WorkerErrorCode.cancelled,
        message: 'Task cancelled',
        retryable: false,
        stage: WorkerTaskStage.validation,
      );
    }

    final userText = request.input.text?.trim() ?? '';
    final imageBytes = request.input.imageBytes;
    final hasImage = imageBytes != null && imageBytes.isNotEmpty;

    if (userText.isEmpty && !hasImage) {
      throw const WorkerError(
        code: WorkerErrorCode.invalidTask,
        message: 'User prompt or image is required for text.direct.v1',
        retryable: false,
        stage: WorkerTaskStage.validation,
      );
    }

    final decision = GemmaGenerationOutputLimit.resolveTextDirect(
      prompt: userText,
      explicitMaxOutputTokens: request.options.maxOutputTokens,
      maxOutputTokensSpecified: request.options.maxOutputTokensSpecified,
      longForm: request.options.longForm,
    );
    developer.log(decision.logLine, name: 'EdgeMintTaskEngine');
    final taskType = request.sourceTaskType.isNotEmpty
        ? request.sourceTaskType
        : request.type;
    final liveAdmission = await plan.reevaluate(
      taskType: taskType,
      wantsVision: hasImage,
    );
    final selection = liveAdmission ??
        plan.selectionFor(
          taskType: taskType,
          wantsVision: hasImage,
        );
    final blocked = rejectionFor(selection);
    if (blocked != null) {
      throw blocked;
    }
    if (selection != null && hasImage && !selection.multimodalEligible) {
      developer.log(
        '[DEVICE CONFIG] vision restricted reason=${selection.reason}; '
        'resident model stays loaded',
        name: 'EdgeMintTaskEngine',
      );
    }
    _rejectContextMismatch(plan, selection);
    var stageOutputLimit =
        selection?.selectedOutputLimit(decision.answerClass) ??
        decision.effectiveOutputLimit;
    var sampling = selection == null
        ? null
        : GenerationSampling.forAnswerClass(decision.answerClass);
    var stageBudget = selection?.longFormBudget;
    var maxStages = selection?.maxStages;
    var hardMaxStages = selection?.hardMaxStages;

    final llmStart = DateTime.now();
    final staged = await GemmaStagedDirectGeneration.run(
      decision: decision,
      prompt: userText,
      maxStages: maxStages,
      hardMaxStages: hardMaxStages,
      executionBudget: stageBudget,
      readSignals: plan.readSignals,
      generateStage: (stageIndex, stagePrompt) async {
        if (stageIndex > 0) {
          final again = await plan.reevaluate(
            taskType: taskType,
            wantsVision: hasImage,
          );
          final stageBlocked = rejectionFor(again);
          if (stageBlocked != null) {
            throw stageBlocked;
          }
          if (again != null) {
            _rejectContextMismatch(plan, again);
            stageOutputLimit = again.selectedOutputLimit(decision.answerClass);
            sampling = GenerationSampling.forAnswerClass(decision.answerClass);
            stageBudget = again.longFormBudget;
            maxStages = again.maxStages;
            hardMaxStages = again.hardMaxStages;
          }
        }
        WorkerPipelineLog.event(
          WorkerPipelineLog.exec,
          'assignment.generation.stage_started',
          'Direct generation stage started '
          'stageIndex=$stageIndex '
          'promptChars=${stagePrompt.length} '
          'outputLimit=$stageOutputLimit '
          'continuation=${stageIndex > 0}',
          assignmentId: assignmentId,
          taskType: taskType,
          attributes: {
            'stage': 'direct',
            'inputChars': stagePrompt.length,
            'reason': stageIndex == 0 ? 'initial' : 'continuation',
          },
        );
        final runner = runStage;
        if (runner != null) {
          return runner(stageIndex, stagePrompt, stageOutputLimit, sampling);
        }
        final receipt = await qwenProcessor.runDirectUserGeneration(
          stagePrompt,
          signingKey: signingKey,
          imageBytes: stageIndex == 0 && hasImage ? imageBytes : null,
          maxOutputTokens: stageOutputLimit,
          temperature: sampling?.temperature,
          topP: sampling?.topP,
        );
        return GemmaStagePiece(
          text: receipt.text,
          stopReason: receipt.stopReason,
          generatedChunks: receipt.generatedChunks,
          generatedTokens: receipt.generatedTokens,
        );
      },
    );
    final generation = DirectGenerationReceipt(
      text: DirectAnswerInstruction.stripTrailingInvitation(staged.text),
      stopReason: staged.stopReason,
      configuredOutputLimit: stageOutputLimit,
      generatedChunks: staged.generatedChunks,
      generatedTokens: staged.generatedTokens,
    );
    metrics.llmMs = DateTime.now().difference(llmStart).inMilliseconds;
    final continued =
        decision.staged ||
        staged.stagesUsed > 1 ||
        staged.stopReason == GemmaGenerationOutputLimit.leaseBudgetExhausted ||
        staged.stopReason == GemmaGenerationOutputLimit.longFormStageLimit;
    developer.log(
      decision.completionLog(
        generatedChunks: generation.generatedChunks,
        generatedTokens: generation.generatedTokens,
        truncated: continued ? staged.truncated : generation.hitOutputLimit,
      ),
      name: 'EdgeMintTaskEngine',
    );

    return resultFor(
      request: request,
      generation: generation,
      metrics: metrics,
      truncated: continued ? staged.truncated : null,
    );
  }

  static WorkerTaskResult resultFor({
    required WorkerTaskRequest request,
    required DirectGenerationReceipt generation,
    required WorkerTaskMetrics metrics,
    bool? truncated,
  }) {
    final reportedTruncated =
        truncated ??
        (generation.hitOutputLimit ||
            generation.stopReason ==
                GemmaGenerationOutputLimit.longFormStageLimit);
    final evidence = <String, dynamic>{
      'rawText': generation.text,
      'modelTranscript': generation.text,
      'configuredOutputLimit': generation.configuredOutputLimit,
      'generatedChunks': generation.generatedChunks,
      'generatedTokens': generation.generatedTokens,
      'stopReason': generation.stopReason,
      'truncated': reportedTruncated,
    };
    final freeForm = _freeFormTextDirect(request);
    if (truncated == false) {
      return WorkerTaskResult(
        schemaVersion: request.schemaVersion,
        taskId: request.taskId,
        status: WorkerResultStatus.succeeded,
        output: evidence,
        metrics: metrics.toJson(),
      );
    }
    final stageLimited =
        generation.stopReason ==
            GemmaGenerationOutputLimit.longFormStageLimit ||
        generation.stopReason ==
            GemmaGenerationOutputLimit.leaseBudgetExhausted;
    if (stageLimited) {
      if (freeForm || request.options.allowTruncatedOutput) {
        return WorkerTaskResult(
          schemaVersion: request.schemaVersion,
          taskId: request.taskId,
          status: WorkerResultStatus.succeededWithTruncation,
          output: evidence,
          metrics: metrics.toJson(),
        );
      }
      return WorkerTaskResult(
        schemaVersion: request.schemaVersion,
        taskId: request.taskId,
        status: WorkerResultStatus.failed,
        output: evidence,
        metrics: metrics.toJson(),
        error: WorkerError(
          code: WorkerErrorCode.longFormIncomplete,
          message:
              'Long-form generation reached the stage safety limit '
              'while the text was still incomplete',
          retryable: false,
          stage: WorkerTaskStage.llm,
        ),
      );
    }
    final partialSuccess =
        generation.hitOutputLimit &&
        freeForm &&
        generation.text.trim().isNotEmpty;
    if (generation.hitOutputLimit &&
        !partialSuccess &&
        !request.options.allowTruncatedOutput) {
      return WorkerTaskResult(
        schemaVersion: request.schemaVersion,
        taskId: request.taskId,
        status: WorkerResultStatus.failed,
        output: evidence,
        metrics: metrics.toJson(),
        error: WorkerError(
          code: WorkerErrorCode.outputSchemaMismatch,
          message:
              'Generation hit output limit '
              '(${generation.generatedChunks}/${generation.configuredOutputLimit} chunks, '
              'stopReason=${GemmaGenerationOutputLimit.outputLimit})',
          retryable: false,
          stage: WorkerTaskStage.llm,
        ),
      );
    }
    return WorkerTaskResult(
      schemaVersion: request.schemaVersion,
      taskId: request.taskId,
      status: WorkerResultStatus.succeeded,
      output: evidence,
      metrics: metrics.toJson(),
    );
  }

  static void _rejectContextMismatch(
    DeviceInferencePlan plan,
    ModelSelection? selection,
  ) {
    if (selection == null || !selection.admitted) {
      return;
    }
    final resident = plan.readResidentEngine?.call();
    if (resident == null) {
      return;
    }
    final sameModel = selection.selectedModelId == resident.modelVersionId ||
        selection.reasonCodes.contains('resident_model_reuse');
    if (!sameModel || selection.selectedContextTokens == resident.contextTokens) {
      return;
    }
    throw WorkerError(
      code: WorkerErrorCode.modelNotAvailable,
      message:
          'Selected context ${selection.selectedContextTokens} does not match '
          'the loaded engine window ${resident.contextTokens}.',
      retryable: true,
      stage: WorkerTaskStage.llm,
    );
  }

  /// Free-form text.direct has no output schema. A non-empty cap hit is a
  /// truncated success. Structured contracts still fail when incomplete.
  static bool _freeFormTextDirect(WorkerTaskRequest request) {
    final options = request.options;
    return options.outputSchema == null &&
        options.summarize == null &&
        (options.allowedLabels == null || options.allowedLabels!.isEmpty);
  }
}
