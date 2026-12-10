import 'dart:async';

import 'package:flutter/material.dart';

import '../runtime/worker_app_update.dart';
import '../worker_app_controller.dart';
import 'worker_theme.dart';

/// Offered app update with its install button. Shown on the home tab and on
/// the sign-in screen, so a signed-out phone can still update.
class WorkerAppUpdateCard extends StatelessWidget {
  const WorkerAppUpdateCard({super.key, required this.controller});

  final WorkerAppController controller;

  @override
  Widget build(BuildContext context) {
    final phase = controller.appUpdatePhase;
    final busy =
        phase == WorkerAppUpdatePhase.downloading ||
        phase == WorkerAppUpdatePhase.installing;
    final downloadAmount = phase == WorkerAppUpdatePhase.downloading
        ? _appUpdateDownloadAmount(controller)
        : null;
    final title = switch (phase) {
      WorkerAppUpdatePhase.downloading =>
        'Downloading update ${(controller.appUpdateProgress * 100).toStringAsFixed(0)}%',
      WorkerAppUpdatePhase.installing =>
        controller.appUpdateFromPlay
            ? 'Opening Google Play…'
            : 'Opening installer…',
      WorkerAppUpdatePhase.failed => 'App update failed',
      WorkerAppUpdatePhase.available || WorkerAppUpdatePhase.idle =>
        controller.appUpdateMandatory ? 'Required app update' : 'App update',
    };
    final actionLabel = phase == WorkerAppUpdatePhase.failed
        ? 'Try again'
        : controller.appUpdateFromPlay
        ? 'Update with Google Play'
        : 'Update app';

    return Semantics(
      container: true,
      label: 'Application update',
      child: Container(
        padding: const EdgeInsets.all(16),
        decoration: workerPanelDecoration(
          borderColor: WorkerColors.primary.withValues(alpha: 0.25),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                const Icon(
                  Icons.system_update_alt,
                  color: WorkerColors.primary,
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Text(
                    title,
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                ),
              ],
            ),
            if (controller.appUpdateFromPlay) ...[
              const SizedBox(height: 8),
              const Text(
                'Google Play',
                style: TextStyle(color: WorkerColors.onSurfaceVariant),
              ),
            ] else if (controller.appUpdateVersionName != null) ...[
              const SizedBox(height: 8),
              Text(
                'Version ${controller.appUpdateVersionName}',
                style: const TextStyle(color: WorkerColors.onSurfaceVariant),
              ),
            ],
            if (controller.appUpdateMandatory &&
                phase != WorkerAppUpdatePhase.downloading &&
                phase != WorkerAppUpdatePhase.installing) ...[
              const SizedBox(height: 8),
              const Text(
                'Install this update to continue.',
                style: TextStyle(color: WorkerColors.onSurfaceVariant),
              ),
            ],
            if (controller.appUpdateNotes != null &&
                phase != WorkerAppUpdatePhase.downloading &&
                phase != WorkerAppUpdatePhase.installing) ...[
              const SizedBox(height: 8),
              Text(
                controller.appUpdateNotes!,
                maxLines: 4,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(color: WorkerColors.onSurfaceVariant),
              ),
            ],
            if (controller.appUpdateError != null) ...[
              const SizedBox(height: 8),
              Text(
                controller.appUpdateError!,
                style: const TextStyle(color: WorkerColors.error),
              ),
            ],
            if (controller.appUpdateNotice != null &&
                controller.appUpdateError == null) ...[
              const SizedBox(height: 8),
              Text(
                controller.appUpdateNotice!,
                style: const TextStyle(color: WorkerColors.onSurfaceVariant),
              ),
            ],
            if (busy) ...[
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(8),
                  child: LinearProgressIndicator(
                    value: phase == WorkerAppUpdatePhase.installing
                        ? null
                        : controller.appUpdateProgress.clamp(0.0, 1.0),
                    backgroundColor: WorkerColors.outlineVariant,
                    color: WorkerColors.primary,
                    minHeight: 8,
                  ),
                ),
              ),
              if (downloadAmount != null)
                Padding(
                  padding: const EdgeInsets.only(top: 8),
                  child: Text(
                    downloadAmount,
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                ),
            ],
            if (!busy)
              Padding(
                padding: const EdgeInsets.only(top: 16),
                child: Align(
                  alignment: Alignment.centerRight,
                  child: FilledButton(
                    onPressed: () {
                      unawaited(controller.installOfferedAppUpdate());
                    },
                    child: Text(actionLabel),
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

/// Same whole-megabyte amount as the model download card.
String? _appUpdateDownloadAmount(WorkerAppController controller) {
  final total = controller.appUpdateBytesTotal;
  if (total <= 0) {
    return null;
  }
  final done = controller.appUpdateBytesDone.clamp(0, total);
  final amount = '${_megabytes(done)} of ${_megabytes(total)} MB';
  return amount;
}

String _megabytes(int bytes) => (bytes / 1000000).round().toString();
