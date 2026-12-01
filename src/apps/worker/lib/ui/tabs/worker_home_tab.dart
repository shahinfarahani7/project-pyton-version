import 'dart:async';

import 'package:flutter/material.dart';

import '../../runtime/worker_app_update.dart';
import '../../runtime/worker_fibonai_earnings.dart';
import '../../worker_app_controller.dart';
import '../worker_app_update_card.dart';
import '../worker_mascot.dart';
import '../worker_theme.dart';
import 'worker_models_tab.dart';

class WorkerHomeTab extends StatefulWidget {
  const WorkerHomeTab({super.key, required this.controller});

  final WorkerAppController controller;

  @override
  State<WorkerHomeTab> createState() => _WorkerHomeTabState();
}

class _WorkerHomeTabState extends State<WorkerHomeTab> {
  @override
  void initState() {
    super.initState();
  }

  @override
  Widget build(BuildContext context) {
    final controller = widget.controller;
    final wide = MediaQuery.sizeOf(context).width >= 900;
    return ListenableBuilder(
      listenable: controller,
      builder: (context, _) {
        final locked = controller.blocksAppUntilUpdate;
        return ListView(
          padding: EdgeInsets.fromLTRB(wide ? 24 : 16, 16, wide ? 24 : 16, 24),
          children: [
            if (controller.showsAppUpdateCard)
              Padding(
                padding: const EdgeInsets.only(bottom: 16),
                child: WorkerAppUpdateCard(controller: controller),
              ),
            if (!locked && controller.showsModelUpdateCard)
              Padding(
                padding: const EdgeInsets.only(bottom: 16),
                child: _ModelUpdateCard(controller: controller),
              ),
            if (controller.showsModelDownloadProgressCard)
              Padding(
                padding: const EdgeInsets.only(bottom: 16),
                child: WorkerModelDownloadProgressCard(controller: controller),
              ),
            if (!locked) ...[
              _WorkerCharacter(
                working: mascotIsWorking(controller.executionStatus.phase),
              ),
              const SizedBox(height: 16),
              _HomeStatRow(
                tasksCompleted: controller.tasksProcessed,
                fibonaiAtomic: controller.displayedFibonaiAtomic,
              ),
            ],
          ],
        );
      },
    );
  }
}

class _WorkerCharacter extends StatelessWidget {
  const _WorkerCharacter({required this.working});

  final bool working;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      height: 220,
      clipBehavior: Clip.antiAlias,
      alignment: Alignment.center,
      decoration: workerPanelDecoration(),
      child: WorkerMascotAnimation(working: working, height: 196),
    );
  }
}

class _HomeStatRow extends StatelessWidget {
  const _HomeStatRow({
    required this.tasksCompleted,
    required this.fibonaiAtomic,
  });

  final int tasksCompleted;
  final int fibonaiAtomic;

  @override
  Widget build(BuildContext context) {
    final fibonaiTotal = fibonaiAtomic;
    return IntrinsicHeight(
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Expanded(
            child: _StatCard(
              label: 'Tasks completed',
              value: '$tasksCompleted',
            ),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: _StatCard(
              label: 'Fibonai',
              value: formatFibonaiAtomic(fibonaiTotal),
            ),
          ),
        ],
      ),
    );
  }
}

class _StatCard extends StatelessWidget {
  const _StatCard({required this.label, required this.value});

  final String label;
  final String value;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(16),
      decoration: workerPanelDecoration(),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            label,
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(
              color: WorkerColors.onSurfaceVariant,
              fontSize: 13,
            ),
          ),
          const SizedBox(height: 8),
          FittedBox(
            fit: BoxFit.scaleDown,
            alignment: Alignment.centerLeft,
            child: Text(
              value,
              maxLines: 1,
              style: Theme.of(context).textTheme.headlineSmall?.copyWith(
                fontWeight: FontWeight.w600,
                color: WorkerColors.primary,
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _ModelUpdateCard extends StatelessWidget {
  const _ModelUpdateCard({required this.controller});

  final WorkerAppController controller;

  @override
  Widget build(BuildContext context) {
    final failed = controller.modelUpdatePhase == WorkerAppUpdatePhase.failed;
    final title = failed ? 'Update failed' : 'Update required';
    return Semantics(
      container: true,
      label: 'Required update',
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
                const Icon(Icons.download_rounded, color: WorkerColors.primary),
                const SizedBox(width: 12),
                Expanded(
                  child: Text(
                    title,
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                ),
              ],
            ),
            if (controller.modelUpdateError != null) ...[
              const SizedBox(height: 8),
              Text(
                controller.modelUpdateError!,
                style: const TextStyle(color: WorkerColors.error),
              ),
            ],
            Padding(
              padding: const EdgeInsets.only(top: 16),
              child: Align(
                alignment: Alignment.centerRight,
                child: FilledButton(
                  onPressed: () {
                    unawaited(controller.installOfferedModelUpdate());
                  },
                  child: Text(failed ? 'Try again' : 'Update'),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
