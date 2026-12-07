import 'package:flutter/material.dart';

import '../../runtime/worker_fibonai_earnings.dart';
import '../../worker_app_controller.dart';
import '../worker_theme.dart';
import '../worker_widgets.dart';

class WorkerEarningsTab extends StatelessWidget {
  const WorkerEarningsTab({super.key, required this.controller});

  final WorkerAppController controller;

  @override
  Widget build(BuildContext context) {
    final wide = MediaQuery.sizeOf(context).width >= 900;
    final horizontal = wide ? 24.0 : 16.0;

    return ListView(
      padding: EdgeInsets.fromLTRB(horizontal, 16, horizontal, 24),
      children: [
        _BalancePanel(controller: controller),
        const SizedBox(height: 16),
        _EarningsChart(atomicPerDay: controller.fibonaiDailyPoints),
      ],
    );
  }
}

class _BalancePanel extends StatelessWidget {
  const _BalancePanel({required this.controller});

  final WorkerAppController controller;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.all(22),
      decoration: workerPanelDecoration(),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'Balance',
            style: Theme.of(
              context,
            ).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w600),
          ),
          const SizedBox(height: 16),
          const Text(
            'Available',
            style: TextStyle(
              color: WorkerColors.onSurfaceVariant,
              fontSize: 13,
            ),
          ),
          const SizedBox(height: 6),
          Text(
            formatFibonaiAtomic(controller.displayedFibonaiAtomic),
            style: Theme.of(context).textTheme.headlineMedium?.copyWith(
              fontWeight: FontWeight.w600,
              color: WorkerColors.primary,
            ),
          ),
          const SizedBox(height: 16),
          const Divider(height: 1),
          const SizedBox(height: 14),
          const Text(
            'Rewards are variable and are not guaranteed.',
            style: TextStyle(
              color: WorkerColors.dim,
              fontSize: 12,
              height: 1.45,
            ),
          ),
        ],
      ),
    );
  }
}

class _EarningsChart extends StatelessWidget {
  const _EarningsChart({required this.atomicPerDay});

  /// Atomic FIBON units per day, as credited by the server.
  final List<double> atomicPerDay;

  @override
  Widget build(BuildContext context) {
    final earnedAtomic = atomicPerDay.fold<int>(
      0,
      (sum, value) => sum + value.round(),
    );
    final summary = earnedAtomic > 0
        ? '${formatFibonaiAtomic(earnedAtomic)} over the last 7 days. '
              'Rewards are variable and are not guaranteed.'
        : 'No FIBON earned in the last 7 days. '
              'Rewards are variable and are not guaranteed.';
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(16),
      decoration: workerPanelDecoration(),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'Earnings',
            style: Theme.of(
              context,
            ).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w600),
          ),
          const SizedBox(height: 6),
          Text(
            summary,
            style: const TextStyle(
              color: WorkerColors.onSurfaceVariant,
              fontSize: 12,
            ),
          ),
          const SizedBox(height: 16),
          WorkerLineChart(
            values: [
              for (final atomic in atomicPerDay) atomic / fibonaiAtomicPerToken,
            ],
            color: WorkerColors.primary,
          ),
        ],
      ),
    );
  }
}
