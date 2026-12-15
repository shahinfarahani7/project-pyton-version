import 'package:flutter/material.dart';

import '../../runtime/diagnostics/a51_rca_diagnostic_page.dart';
import '../../runtime/diagnostics/a51_rca_plan.dart';
import '../../runtime/worker_model_installer.dart';
import '../../worker_app_controller.dart';
import 'worker_profile_credentials_section.dart';

class WorkerProfileTab extends StatelessWidget {
  const WorkerProfileTab({super.key, required this.controller});

  final WorkerAppController controller;

  @override
  Widget build(BuildContext context) {
    final wide = MediaQuery.sizeOf(context).width >= 900;
    return ListView(
      padding: EdgeInsets.fromLTRB(wide ? 24 : 16, 16, wide ? 24 : 16, 24),
      children: [
        WorkerProfileCredentialsSection(controller: controller),
        if (A51RcaFlags.enabled) ...[
          const SizedBox(height: 16),
          ListTile(
            title: const Text('Runtime diagnostics'),
            subtitle: const Text(
              'A51 pilot. Idle until you start a test. The installed model stays in place.',
            ),
            onTap: () {
              Navigator.of(context).push(
                MaterialPageRoute<void>(
                  builder: (_) => A51RcaDiagnosticPage(
                    exclusive: (body) => controller.holdInferenceExclusive(body),
                    resolveModelPath:
                        WorkerModelInstaller.installedModelPathForVerification,
                  ),
                ),
              );
            },
          ),
        ],
      ],
    );
  }
}
