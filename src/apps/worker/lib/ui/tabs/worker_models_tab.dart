import 'dart:async';

import 'package:flutter/material.dart';

import '../../runtime/model_package_installer.dart' show ModelPackageStage;
import '../../worker_app_controller.dart';
import '../worker_theme.dart';

class WorkerModelsTab extends StatelessWidget {
  const WorkerModelsTab({
    super.key,
    required this.controller,
    required this.onDownload,
  });

  final WorkerAppController controller;
  final VoidCallback onDownload;

  @override
  Widget build(BuildContext context) {
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        WorkerModelCard(controller: controller, onDownload: onDownload),
        const SizedBox(height: 12),
        Container(
          padding: const EdgeInsets.all(16),
          decoration: workerPanelDecoration(),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'OCR models',
                style: Theme.of(context).textTheme.titleMedium,
              ),
              const SizedBox(height: 8),
              Text(
                controller.ocrModelsReady
                    ? 'PaddleOCR assets verified on device.'
                    : 'OCR assets not detected — sideload with tools/push_paddleocr_models_to_device.ps1',
                style: const TextStyle(color: WorkerColors.onSurfaceVariant),
              ),
            ],
          ),
        ),
      ],
    );
  }
}

/// Shown on Home while the on-device model is downloading or finishing install.
class WorkerModelDownloadProgressCard extends StatelessWidget {
  const WorkerModelDownloadProgressCard({super.key, required this.controller});

  final WorkerAppController controller;

  @override
  Widget build(BuildContext context) {
    final paused = controller.isGemmaDownloadPaused;
    final pausing = controller.isGemmaDownloadPausePending;
    final progress = controller.modelProgress.clamp(0.0, 1.0);
    final stage = controller.modelPackageStage;
    // Package path: the bar is download progress only; the steps after the
    // last byte (verify, activate) are named instead of shown as 99-100%.
    final installing = stage != null
        ? !paused && !pausing && stage != ModelPackageStage.downloading
        : !paused && !pausing && controller.isGemmaDownloading && progress >= 1.0;
    final title = paused
        ? 'Paused at ${(progress * 100).toStringAsFixed(0)}%'
        : pausing
        ? 'Pausing…'
        : stage != null
        ? _packageStageTitle(stage, progress)
        : installing
        ? 'Installing…'
        : 'Downloading ${(progress * 100).toStringAsFixed(0)}%';
    final detail = stage == null ? null : _packageDetail(controller, stage, paused);

    return Container(
      padding: const EdgeInsets.all(16),
      decoration: workerPanelDecoration(
        borderColor: WorkerColors.primary.withValues(alpha: 0.25),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(Icons.cloud_download, color: WorkerColors.primary),
              const SizedBox(width: 12),
              Expanded(
                child: Text(
                  title,
                  style: Theme.of(context).textTheme.titleMedium,
                ),
              ),
            ],
          ),
          Padding(
            padding: const EdgeInsets.only(top: 12),
            child: ClipRRect(
              borderRadius: BorderRadius.circular(8),
              child: LinearProgressIndicator(
                value: installing ? null : progress,
                backgroundColor: WorkerColors.outlineVariant,
                color: WorkerColors.primary,
                minHeight: 8,
              ),
            ),
          ),
          if (detail != null)
            Padding(
              padding: const EdgeInsets.only(top: 8),
              child: Text(
                detail,
                style: Theme.of(context).textTheme.bodySmall,
              ),
            ),
          if (paused ||
              pausing ||
              (!installing && controller.isGemmaDownloading) ||
              (stage == ModelPackageStage.verifying && controller.isGemmaDownloading))
            Padding(
              padding: const EdgeInsets.only(top: 16),
              child: Align(
                alignment: Alignment.centerRight,
                child: paused
                    ? FilledButton.tonalIcon(
                        onPressed: () {
                          unawaited(controller.downloadGemmaModel());
                        },
                        icon: const Icon(Icons.play_arrow),
                        label: const Text('Resume'),
                      )
                    : OutlinedButton.icon(
                        onPressed: pausing
                            ? null
                            : controller.pauseGemmaModelDownload,
                        icon: Icon(pausing ? Icons.hourglass_top : Icons.pause),
                        label: Text(pausing ? 'Pausing…' : 'Pause'),
                      ),
              ),
            ),
        ],
      ),
    );
  }
}

String _packageStageTitle(ModelPackageStage stage, double progress) => switch (stage) {
      ModelPackageStage.checking => 'Checking model…',
      ModelPackageStage.downloading => 'Downloading ${(progress * 100).toStringAsFixed(0)}%',
      ModelPackageStage.installing => 'Installing…',
      ModelPackageStage.verifying => 'Verifying model…',
      ModelPackageStage.activating => 'Activating…',
    };

String? _packageDetail(
  WorkerAppController controller,
  ModelPackageStage stage,
  bool paused,
) {
  final total = controller.modelBytesTotal;
  if (total <= 0) return null;
  final done = controller.modelBytesDone.clamp(0, total);
  final amount = '${_megabytes(done)} of ${_megabytes(total)} MB';
  if (stage != ModelPackageStage.downloading) {
    return done >= total ? 'Download complete · $amount' : amount;
  }
  final rate = controller.modelBytesPerSecond;
  if (paused || rate == null || rate <= 0) return amount;
  final speed = '${(rate / 1000000).toStringAsFixed(1)} MB/s';
  final seconds = (total - done) / rate;
  return '$amount · $speed · ${_remaining(seconds)}';
}

String _megabytes(int bytes) => (bytes / 1000000).round().toString();

String _remaining(double seconds) {
  if (seconds < 60) return 'less than a minute left';
  final minutes = (seconds / 60).round();
  if (minutes < 60) return 'about $minutes min left';
  final hours = minutes ~/ 60;
  return 'about $hours h ${minutes % 60} min left';
}

class WorkerModelCard extends StatelessWidget {
  const WorkerModelCard({
    super.key,
    required this.controller,
    required this.onDownload,
  });

  final WorkerAppController controller;
  final VoidCallback onDownload;

  @override
  Widget build(BuildContext context) {
    final progressLabel = switch (controller.modelPhase) {
      ModelInstallPhase.idle =>
        controller.usesDevMockInference
            ? 'Dev mock ready (x86)'
            : 'Not installed',
      ModelInstallPhase.downloading =>
        'Downloading ${(controller.modelProgress * 100).toStringAsFixed(0)}%',
      ModelInstallPhase.paused =>
        'Paused at ${(controller.modelProgress * 100).toStringAsFixed(0)}%',
      ModelInstallPhase.ready =>
        controller.usesDevMockInference
            ? 'Dev mock ready (x86 emulator)'
            : 'Installed',
      ModelInstallPhase.failed => controller.modelError ?? 'Install failed',
    };

    return Container(
      padding: const EdgeInsets.all(16),
      decoration: workerPanelDecoration(
        borderColor: WorkerColors.primary.withValues(alpha: 0.25),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(progressLabel, style: Theme.of(context).textTheme.titleMedium),
          if (controller.modelPhase == ModelInstallPhase.downloading)
            Padding(
              padding: const EdgeInsets.only(top: 12),
              child: ClipRRect(
                borderRadius: BorderRadius.circular(8),
                child: LinearProgressIndicator(
                  value: controller.modelProgress,
                  backgroundColor: WorkerColors.outlineVariant,
                  color: WorkerColors.primary,
                  minHeight: 8,
                ),
              ),
            ),
          const SizedBox(height: 16),
          SizedBox(
            width: double.infinity,
            child: FilledButton.tonalIcon(
              onPressed:
                  controller.canStartGemmaDownload && !controller.isGemmaReady
                  ? onDownload
                  : null,
              icon: Icon(
                controller.isGemmaReady
                    ? Icons.check_circle
                    : Icons.cloud_download,
              ),
              label: Text(controller.modelDownloadButtonLabel),
            ),
          ),
        ],
      ),
    );
  }
}
