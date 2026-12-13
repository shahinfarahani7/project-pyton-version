import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_gemma/flutter_gemma.dart';

import '../contracts/worker_error.dart';
import '../models/worker_model_catalog.dart';
import 'device_inference_plan.dart';
import 'gemma_generation_output_limit.dart';
import 'generation_watch.dart';
import 'memory_sample.dart';
import 'runtime_safety_controller.dart';
import 'worker_inference_gate.dart';
import 'gemma_multimodal_vision_runtime.dart';
import 'gemma_model_runtime_manager.dart';
import 'inference_adapter.dart';
import 'model_runtime_manager.dart';
import 'worker_event_recorder.dart';
import 'worker_model_events.dart';
import 'worker_pipeline_log.dart';

/// Runs task prompts through the active on-device Gemma model.
class GemmaLiteRtInferenceAdapter implements InferenceAdapter {
  GemmaLiteRtInferenceAdapter({
    GemmaModelRuntimeManager? runtimeManager,
    this.maxOutputTokens = 256,
    this.temperature = 0.1,
    this.topK = 20,
    this.topP = 0.8,
  }) : _runtime = runtimeManager ?? GemmaModelRuntimeManager();

  final GemmaModelRuntimeManager _runtime;
  final int maxOutputTokens;
  final double temperature;
  final int topK;
  final double topP;

  /// When true, omit the default EdgeMint system instruction (portal direct prompt).
  bool usePortalPassthroughChat = false;

  /// One-shot rule for portal answers. Null keeps raw passthrough (OCR).
  String? portalSessionSystemInstruction;

  static const defaultSystemInstruction =
      'You are EdgeMint worker AI. '
      'Answer concisely for the assigned task payload.';

  /// System text actually passed to Gemma for this session.
  static String? resolveChatSystemInstruction({
    required bool portalPassthrough,
    String? portalSessionSystemInstruction,
  }) {
    final custom = portalSessionSystemInstruction?.trim();
    if (custom != null && custom.isNotEmpty) {
      return custom;
    }
    if (portalPassthrough) {
      return null;
    }
    return defaultSystemInstruction;
  }

  ModelRuntimeManager get runtimeManager => _runtime;

  @override
  InferenceBackend get backend => InferenceBackend.liteRt;

  void _log(String message) {
    WorkerPipelineLog.info(WorkerPipelineLog.exec, message);
  }

  /// Uploaded milestone. The message carries timings and counts, never prompt text.
  void _trace(
    String eventCode,
    String message, {
    required String stage,
    required int inputChars,
    String? reason,
  }) {
    WorkerPipelineLog.event(
      WorkerPipelineLog.model,
      eventCode,
      message,
      attributes: {
        'backend': backend.name,
        'stage': stage,
        'inputChars': inputChars,
        'reason': ?reason,
      },
    );
  }

  String _preview(String value, {int maxLength = 1200}) {
    final normalized = value.replaceAll('\n', r'\n');
    if (normalized.length <= maxLength) {
      return normalized;
    }
    return '${normalized.substring(0, maxLength)}...';
  }

  @override
  Future<void> loadVerified(
    ModelArtifact artifact, {
    required String signingKey,
  }) {
    return loadResidentForInput(
      artifact,
      signingKey: signingKey,
      enableVision: false,
    );
  }

  /// Resident load that can start multimodal when the assignment image is already known.
  Future<void> loadResidentForInput(
    ModelArtifact artifact, {
    required String signingKey,
    required bool enableVision,
  }) {
    return _runtime.ensureResidentForAssignment(
      artifact: artifact,
      signingKey: signingKey,
      enableVision: enableVision,
    );
  }

  @override
  Future<InferenceOutput> run({
    required Uint8List inputBytes,
    required Uint8List? resumedState,
    Future<void> Function(int progressMilli)? onProgress,
    bool Function()? shouldContinue,
  }) {
    return runUserPrompt(
      prompt: utf8.decode(inputBytes),
      imageBytes: null,
      resumedState: resumedState,
      onProgress: onProgress,
      shouldContinue: shouldContinue,
    );
  }

  /// Text-only or multimodal user turn through the resident Gemma model.
  Future<InferenceOutput> runUserPrompt({
    required String prompt,
    Uint8List? imageBytes,
    required Uint8List? resumedState,
    Future<void> Function(int progressMilli)? onProgress,
    int? maxOutputTokensOverride,
    double? temperature,
    double? topP,
    bool Function()? shouldContinue,
  }) async {
    final multimodal = imageBytes != null && imageBytes.isNotEmpty;
    if (multimodal) {
      try {
        await _runtime.ensureMultimodalVisionEngine();
      } on WorkerError {
        rethrow;
      } catch (error) {
        final classified =
            GemmaLitertMultimodalVisionPolicy.classifyInferenceFailure(error);
        if (classified != null) {
          throw classified;
        }
        rethrow;
      }
    } else {
      _log(
        GemmaLitertMultimodalVisionPolicy.visionRuntimeLogLine(
          visionExecutorLoaded: _runtime.visionExecutorLoaded,
          multimodal: false,
        ),
      );
    }

    WorkerInferenceGate.instance.ensureAcceptsWork();
    return _runtime.withFreshSession(
      stageId: multimodal ? 'multimodal' : 'inference',
      sessionOwner: 'GemmaLiteRtInferenceAdapter.runUserPrompt',
      body: () => _runInFreshSession(
        prompt: prompt,
        imageBytes: imageBytes,
        resumedState: resumedState,
        onProgress: onProgress,
        maxOutputTokensOverride: maxOutputTokensOverride,
        temperature: temperature,
        topP: topP,
        shouldContinue: shouldContinue,
      ),
    );
  }

  Future<InferenceOutput> _runInFreshSession({
    required String prompt,
    Uint8List? imageBytes,
    required Uint8List? resumedState,
    Future<void> Function(int progressMilli)? onProgress,
    int? maxOutputTokensOverride,
    double? temperature,
    double? topP,
    bool Function()? shouldContinue,
  }) async {
    final model = _runtime.requireModel();
    final stopwatch = Stopwatch()..start();
    final outputTokenCap = maxOutputTokensOverride ?? maxOutputTokens;
    final multimodal = imageBytes != null && imageBytes.isNotEmpty;
    final stageName = multimodal ? 'multimodal' : 'inference';
    String? nativeStopReason;

    _log(
      '[LLM START] model=${WorkerModelCatalog.displayName} '
      'multimodal=$multimodal promptChars=${prompt.length} '
      'imageBytes=${imageBytes?.length ?? 0}',
    );
    _log('[LLM REQUEST] prompt="${_preview(prompt)}"');

    try {
      await onProgress?.call(resumedState == null ? 100 : 500);

      _log('[LLM SESSION] creating multimodal=$multimodal');
      _trace(
        ModelEventCodes.inferenceSessionOpening,
        'Inference session opening elapsedMs=${stopwatch.elapsedMilliseconds} '
        'promptChars=${prompt.length} multimodal=$multimodal '
        'outputLimit=$outputTokenCap backend=${backend.name}',
        stage: stageName,
        inputChars: prompt.length,
      );
      final chat = await model.createChat(
        temperature: temperature ?? this.temperature,
        topK: topK,
        topP: topP ?? this.topP,
        maxOutputTokens: outputTokenCap,
        supportImage: multimodal,
        modelType: ModelType.gemma4,
        systemInstruction: resolveChatSystemInstruction(
          portalPassthrough: usePortalPassthroughChat,
          portalSessionSystemInstruction: portalSessionSystemInstruction,
        ),
      );
      _log('[LLM SESSION] created');
      _trace(
        ModelEventCodes.inferenceSessionReady,
        'Inference session ready elapsedMs=${stopwatch.elapsedMilliseconds} '
        'promptChars=${prompt.length} multimodal=$multimodal '
        'outputLimit=$outputTokenCap',
        stage: stageName,
        inputChars: prompt.length,
      );
      final passedTemperature = temperature ?? this.temperature;
      final passedTopP = topP ?? this.topP;
      final override = temperature != null || topP != null;
      _log(
        '[SAMPLING CONFIG] '
        'requestedTemperature=${temperature ?? 'none'} '
        'requestedTopP=${topP ?? 'none'} '
        'effectiveTemperature=unverified '
        'effectiveTopP=unverified '
        'effectiveTopK=unverified '
        'passedTemperature=$passedTemperature '
        'passedTopP=$passedTopP '
        'passedTopK=$topK '
        'source=${override ? 'session_override' : 'engine_default'}',
      );

      try {
        if (multimodal) {
          await chat.addQueryChunk(
            Message.withImage(
              text: prompt,
              imageBytes: imageBytes,
              isUser: true,
            ),
          );
        } else {
          await chat.addQueryChunk(Message.text(text: prompt, isUser: true));
        }
        await onProgress?.call(700);
        _trace(
          ModelEventCodes.inferencePromptSubmitted,
          'Prompt submitted to the native runtime '
          'elapsedMs=${stopwatch.elapsedMilliseconds} '
          'promptChars=${prompt.length} multimodal=$multimodal',
          stage: stageName,
          inputChars: prompt.length,
        );

        _log(
          '[LLM INFERENCE] generation started '
          'configuredOutputLimit=$outputTokenCap',
        );
        final generationWatch = GenerationWatch(
          confirmNativeStop: true,
          readSafety: _liveSafety,
        );
        _trace(
          ModelEventCodes.inferenceGenerationStarted,
          'Native generation started elapsedMs=${stopwatch.elapsedMilliseconds} '
          'prefillTimeoutMs=${generationWatch.prefillTimeout.inMilliseconds} '
          'silenceTimeoutMs=${generationWatch.silenceTimeout.inMilliseconds} '
          'overallDeadlineMs=${generationWatch.overallDeadline.inMilliseconds} '
          'stopConfirmationMs=${generationWatch.stopConfirmationTimeout.inMilliseconds} '
          'confirmNativeStop=${generationWatch.confirmNativeStop} '
          'outputLimit=$outputTokenCap promptChars=${prompt.length}',
          stage: stageName,
          inputChars: prompt.length,
          reason: 'awaiting_first_token',
        );
        final generation = await GemmaChunkGeneration.collect(
          shouldContinue: shouldContinue,
          watch: generationWatch,
          pieces: chat.generateChatResponseAsync().map(
            (response) => switch (response) {
              TextResponse(:final token) => GemmaDecodePiece(token),
              ThinkingResponse(:final content) => GemmaDecodePiece(
                content,
                answer: false,
              ),
              FunctionCallResponse(:final name, :final args) =>
                GemmaDecodePiece('$name($args)'),
              ParallelFunctionCallResponse(:final calls) => GemmaDecodePiece(
                calls.map((call) => '${call.name}(${call.args})').join(', '),
              ),
            },
          ),
          configuredOutputLimit: outputTokenCap,
          onStop: () => _stopGeneration(chat),
        );
        if (generation.stopReason == GemmaGenerationOutputLimit.cancelled) {
          throw const WorkerError(
            code: WorkerErrorCode.cancelled,
            message: 'Task cancelled',
            retryable: false,
            stage: WorkerTaskStage.llm,
          );
        }
        if (stopwatch.isRunning) {
          stopwatch.stop();
        }
        if (generation.stopReason == 'repetition') {
          _log(
            '[LLM REPETITION STOP] outputChars=${generation.text.length} '
            'generatedChunks=${generation.generatedChunks} '
            'cancelRequested=true',
          );
        }
        _log(
          '[LLM OUTPUT LIMIT] configuredOutputLimit=${generation.configuredOutputLimit} '
          'generatedChunks=${generation.generatedChunks} '
          'generatedTokens=${generation.generatedTokens} '
          'stopReason=${generation.stopReason}',
        );
        _log(
          '[LLM INFERENCE] generation completed '
          'elapsedMs=${stopwatch.elapsedMilliseconds} '
          'stopReason=${generation.stopReason}',
        );
        await onProgress?.call(1000);

        final text = GemmaGenerationOutputLimit.visibleAnswer(generation.text);
        if (text.isEmpty) {
          throw const WorkerError(
            code: WorkerErrorCode.internalError,
            message: 'The model returned no answer',
            retryable: true,
            stage: WorkerTaskStage.llm,
          );
        }
        _log(
          '[LLM OUTPUT] chars=${text.length} elapsedMs=${stopwatch.elapsedMilliseconds}',
        );
        WorkerPipelineLog.event(
          WorkerPipelineLog.model,
          'model.inference.completed',
          'Inference completed',
          level: WorkerEventLevel.debug,
          outcome: WorkerEventOutcome.success,
          duration: stopwatch.elapsed,
          attributes: {
            'backend': backend.name,
            'stage': multimodal ? 'multimodal' : 'inference',
            'inputChars': prompt.length,
            'outputChars': text.length,
            'tokensOut': generation.generatedTokens,
            'reason': generation.stopReason,
          },
        );
        _log('[LLM RESPONSE] response="${_preview(text)}"');

        return InferenceOutput(
          resultBytes: Uint8List.fromList(utf8.encode(text)),
          progressMilli: 1000,
          metrics: {
            'backend': backend.name,
            'modelProfile': WorkerModelCatalog.profileId,
            'inputBytes': multimodal
                ? imageBytes.length
                : utf8.encode(prompt).length,
            'outputChars': text.length,
            'elapsedMs': stopwatch.elapsedMilliseconds,
            'maxTokens':
                DeviceInferencePlan.instance.contextTokensForResidentLoad() ??
                WorkerModelCatalog.runtimeMaxTokens,
            'configuredOutputLimit': generation.configuredOutputLimit,
            'generatedChunks': generation.generatedChunks,
            'generatedTokens': generation.generatedTokens,
            'stopReason': generation.stopReason,
            'truncated': generation.hitOutputLimit,
            'sessionStage': multimodal ? 'multimodal' : 'inference',
            'multimodal': multimodal,
          },
        );
      } on GenerationStopUnconfirmed catch (error) {
        nativeStopReason = error.reason;
        WorkerInferenceGate.instance.markStopUnconfirmed(error.reason);
        throw WorkerError(
          code: WorkerErrorCode.modelNotAvailable,
          message: 'Native generation did not confirm stop (${error.reason}). '
              'This worker will not accept another task.',
          retryable: false,
          stage: WorkerTaskStage.llm,
        );
      } finally {
        if (WorkerInferenceGate.instance.acceptsWork) {
          try {
            await chat.session.close();
            _log('[LLM SESSION] closed');
          } catch (error, stackTrace) {
            WorkerPipelineLog.error(
              WorkerPipelineLog.exec,
              '[LLM SESSION] close failed',
              error,
              stackTrace,
            );
          }
        } else {
          _log('[LLM SESSION] left open; native stop was not confirmed');
        }
      }
    } catch (error, stackTrace) {
      if (stopwatch.isRunning) {
        stopwatch.stop();
      }
      final classified =
          GemmaLitertMultimodalVisionPolicy.classifyInferenceFailure(error);
      final reported = classified ?? error;
      WorkerPipelineLog.failure(
        WorkerPipelineLog.model,
        ModelEventCodes.inferenceFailed,
        'Inference failed',
        error: reported,
        stackTrace: stackTrace,
        errorCode: reported is WorkerError
            ? reported.code.name
            : 'INFERENCE_${reported.runtimeType}'.toUpperCase(),
        duration: stopwatch.elapsed,
        attributes: {
          'stage': stageName,
          'backend': backend.name,
          'inputChars': prompt.length,
          'retryable': reported is WorkerError ? reported.retryable : null,
          'reason': ?nativeStopReason,
        },
      );
      if (classified != null) {
        throw classified;
      }
      rethrow;
    }
  }

  Future<RuntimeSafetyVerdict> _liveSafety() async {
    final reader = DeviceInferencePlan.instance.readMemorySample;
    if (reader == null) {
      return const RuntimeSafetyVerdict.pause(
        RuntimeSafetyReason.memoryPressure,
        'memory_unmeasured',
      );
    }
    final sample = await reader();
    final snapshot = sample.snapshot;
    if (snapshot == null || sample.freshness != MemorySampleFreshness.fresh) {
      return const RuntimeSafetyVerdict.pause(
        RuntimeSafetyReason.memoryPressure,
        'memory_unmeasured',
      );
    }
    return evaluateLiveMemory(const RuntimeSafetyController(), snapshot);
  }

  Future<void> _stopGeneration(InferenceChat chat) async {
    try {
      await chat.stopGeneration();
    } catch (error, stackTrace) {
      WorkerPipelineLog.error(
        WorkerPipelineLog.exec,
        '[LLM SESSION] stop failed',
        error,
        stackTrace,
      );
    }
  }

  @override
  Future<void> dispose() {
    return _runtime.unload(
      reason: ModelUnloadReason.lifecycleShutdown,
      force: true,
    );
  }
}
