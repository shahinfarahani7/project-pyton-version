import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import '../runtime/device_snapshot.dart';
import '../runtime/worker_app_update.dart';
import '../runtime/worker_pipeline_log.dart';

/// Platform bridge for foreground service, device probes, and signing material.
class WorkerRuntimeChannel {
  WorkerRuntimeChannel({MethodChannel? channel})
      : _channel = channel ?? const MethodChannel('io.edgemint/worker_runtime');

  final MethodChannel _channel;

  Future<void> startForegroundService({required String assignmentId, required String taskType}) async {
    try {
      await _channel.invokeMethod<void>('startForegroundService', {
        'assignmentId': assignmentId,
        'taskType': taskType,
      });
    } on PlatformException catch (error, stackTrace) {
      WorkerPipelineLog.failure(
        WorkerPipelineLog.device,
        'service.foreground.start_failed',
        'Android rejected the execution foreground service',
        error: error,
        stackTrace: stackTrace,
        errorCode: error.code,
        assignmentId: assignmentId,
        taskType: taskType,
      );
      rethrow;
    }
  }

  Future<void> allowExecutionWhileLocked() async {
    try {
      await _channel.invokeMethod<void>('allowExecutionWhileLocked');
    } on MissingPluginException {
      return;
    } on PlatformException {
      return;
    }
  }

  Future<void> startAssignmentWatch() async {
    try {
      await _channel.invokeMethod<void>('startAssignmentWatch');
    } on MissingPluginException {
      return;
    } on PlatformException catch (error) {
      WorkerPipelineLog.warn(
        WorkerPipelineLog.device,
        'service.watch.start_failed',
        'Android rejected the assignment watch service; retried on resume',
        error: error,
        errorCode: error.code,
      );
      return;
    }
  }

  Future<void> stopAssignmentWatch() async {
    try {
      await _channel.invokeMethod<void>('stopAssignmentWatch');
    } on MissingPluginException {
      return;
    } on PlatformException {
      return;
    }
  }

  Future<void> updateForegroundStatus({required int progressMilli, required String detail}) async {
    await _channel.invokeMethod<void>('updateForegroundStatus', {
      'progressMilli': progressMilli,
      'detail': detail,
    });
  }

  Future<void> stopForegroundService() async {
    await _channel.invokeMethod<void>('stopForegroundService');
  }

  /// Android 11+ historical exits. Older platforms and channel failures
  /// return an empty list so the caller keeps the reason unknown.
  Future<List<Map<String, dynamic>>> readProcessExitHistory() async {
    try {
      final raw = await _channel.invokeMethod<Map<Object?, Object?>>(
        'readProcessExitHistory',
      );
      final exits = raw?['exits'];
      if (exits is! List) {
        return const [];
      }
      return exits
          .whereType<Map>()
          .map((exit) => Map<String, dynamic>.from(exit))
          .toList();
    } catch (_) {
      return const [];
    }
  }

  Future<DeviceSnapshot> readDeviceSnapshot() async {
    final raw = await _channel.invokeMethod<Map<Object?, Object?>>('readDeviceSnapshot');
    if (raw == null) {
      return _defaultSnapshot();
    }
    return _normalizeSnapshot(
      available: raw['available'] as bool? ?? true,
      batteryPercent: raw['batteryPercent'] as int? ?? 100,
      isCharging: raw['isCharging'] as bool? ?? false,
      isEmulator: raw['isEmulator'] as bool? ?? false,
      isX86Android: raw['isX86Android'] as bool? ?? false,
      thermalState: _thermal(raw['thermalState'] as String?),
      network: _network(raw['network'] as String?),
      freeStorageMb: raw['freeStorageMb'] as int? ?? 4096,
      withinSchedule: raw['withinSchedule'] as bool? ?? true,
      consentsGranted:
          (raw['consentsGranted'] as List<Object?>?)?.cast<String>() ?? const [],
      deviceTotalRamMb: raw['deviceTotalRamMb'] as int?,
      deviceAvailableRamMb: raw['deviceAvailableRamMb'] as int?,
      lowMemoryThresholdMb: raw['lowMemoryThresholdMb'] as int?,
      lowMemory: raw['lowMemory'] as bool?,
      cpuCoreCount: raw['cpuCoreCount'] as int?,
      cpuArchitecture: raw['cpuArchitecture'] as String?,
      cpuAbi: raw['cpuAbi'] as String?,
      cpuPartIds: _intList(raw['cpuPartIds']),
      cpuImplementerIds: _intList(raw['cpuImplementerIds']),
      perCoreMaxFrequencyMHz: _intList(raw['perCoreMaxFrequencyMHz']),
      highestCoreMaxFrequencyMHz: raw['highestCoreMaxFrequencyMHz'] as int?,
      performanceCoreCount: raw['performanceCoreCount'] as int?,
      efficiencyCoreCount: raw['efficiencyCoreCount'] as int?,
      processPssKb: raw['processPssKb'] as int?,
      processPrivateDirtyKb: raw['processPrivateDirtyKb'] as int?,
      javaHeapKb: raw['javaHeapKb'] as int?,
      nativeHeapKb: raw['nativeHeapKb'] as int?,
      deviceManufacturer: raw['deviceManufacturer'] as String?,
      deviceModel: raw['deviceModel'] as String?,
      deviceName: raw['deviceName'] as String?,
      cpuTotalJiffies: _optionalInt(raw['cpuTotalJiffies']),
      cpuIdleJiffies: _optionalInt(raw['cpuIdleJiffies']),
    );
  }

  Future<void> setConsentsGranted(List<String> consents) async {
    await _channel.invokeMethod<void>('setConsentsGranted', consents);
  }

  Future<String?> localStorePath() async {
    return _channel.invokeMethod<String>('localStorePath');
  }

  Future<InstalledAppVersion?> readInstalledAppVersion() async {
    try {
      final raw = await _channel.invokeMethod<Map<Object?, Object?>>(
        'readInstalledAppVersion',
      );
      if (raw == null) {
        return null;
      }
      final versionName = raw['versionName'];
      final versionCode = raw['versionCode'];
      final code = versionCode is int
          ? versionCode
          : versionCode is num
          ? versionCode.toInt()
          : null;
      if (versionName is! String || versionName.isEmpty || code == null || code <= 0) {
        return null;
      }
      return InstalledAppVersion(versionName: versionName, versionCode: code);
    } on MissingPluginException {
      return null;
    } on PlatformException {
      return null;
    }
  }

  Future<WorkerAppInstallPrompt> installDownloadedApk(String path) async {
    final raw = await _channel.invokeMethod<String>('installDownloadedApk', {
      'path': path,
    });
    return parseWorkerAppInstallPrompt(raw);
  }

  Future<PlayAppUpdateOffer?> checkPlayAppUpdate() async {
    try {
      final raw = await _channel.invokeMethod<Map<Object?, Object?>>(
        'checkPlayAppUpdate',
      );
      if (raw == null) {
        return null;
      }
      return PlayAppUpdateOffer.fromMap(raw);
    } on MissingPluginException {
      return null;
    } on PlatformException {
      return null;
    }
  }

  Future<void> startPlayAppUpdate() async {
    await _channel.invokeMethod<String>('startPlayAppUpdate');
  }

  void Function(String? message)? _onInstallFailed;
  void Function(String status)? _onPlayUpdateResult;

  /// Native package installer reports a failure after the install screen closes.
  void bindAppInstallResults(void Function(String? message) onFailed) {
    _onInstallFailed = onFailed;
    _bindPlatformCalls();
  }

  void bindPlayAppUpdateResults(void Function(String status) onResult) {
    _onPlayUpdateResult = onResult;
    _bindPlatformCalls();
  }

  void _bindPlatformCalls() {
    _channel.setMethodCallHandler((call) async {
      final arguments = call.arguments;
      if (call.method == 'apkInstallResult') {
        if (arguments is! Map || arguments['status'] != 'failed') {
          return;
        }
        final message = arguments['message'];
        _onInstallFailed?.call(message is String ? message : null);
        return;
      }
      if (call.method == 'playAppUpdateResult') {
        final status = arguments is Map ? arguments['status'] : null;
        if (status is String) {
          _onPlayUpdateResult?.call(status);
        }
      }
    });
  }

  DeviceSnapshot _normalizeSnapshot({
    required bool available,
    required int batteryPercent,
    required bool isCharging,
    required bool isEmulator,
    required bool isX86Android,
    required ThermalState thermalState,
    required NetworkKind network,
    required int freeStorageMb,
    required bool withinSchedule,
    required List<String> consentsGranted,
    int? deviceTotalRamMb,
    int? deviceAvailableRamMb,
    int? lowMemoryThresholdMb,
    bool? lowMemory,
    int? cpuCoreCount,
    String? cpuArchitecture,
    String? cpuAbi,
    List<int> cpuPartIds = const [],
    List<int> cpuImplementerIds = const [],
    List<int> perCoreMaxFrequencyMHz = const [],
    int? highestCoreMaxFrequencyMHz,
    int? performanceCoreCount,
    int? efficiencyCoreCount,
    int? processPssKb,
    int? processPrivateDirtyKb,
    int? javaHeapKb,
    int? nativeHeapKb,
    String? deviceManufacturer,
    String? deviceModel,
    String? deviceName,
    int? cpuTotalJiffies,
    int? cpuIdleJiffies,
  }) {
    var emulator = isEmulator;
    var percent = batteryPercent;
    var charging = isCharging;
    if (kDebugMode && emulator) {
      percent = percent <= 0 ? 100 : percent;
      charging = true;
    }
    return DeviceSnapshot(
      available: available,
      batteryPercent: percent,
      isCharging: charging,
      isEmulator: emulator,
      isX86Android: isX86Android,
      thermalState: thermalState,
      network: network,
      freeStorageMb: freeStorageMb,
      withinSchedule: withinSchedule,
      consentsGranted: consentsGranted,
      deviceTotalRamMb: deviceTotalRamMb,
      deviceAvailableRamMb: deviceAvailableRamMb,
      lowMemoryThresholdMb: lowMemoryThresholdMb,
      lowMemory: lowMemory,
      cpuCoreCount: cpuCoreCount,
      cpuArchitecture: cpuArchitecture,
      cpuAbi: cpuAbi,
      cpuPartIds: cpuPartIds,
      cpuImplementerIds: cpuImplementerIds,
      perCoreMaxFrequencyMHz: perCoreMaxFrequencyMHz,
      highestCoreMaxFrequencyMHz: highestCoreMaxFrequencyMHz,
      performanceCoreCount: performanceCoreCount,
      efficiencyCoreCount: efficiencyCoreCount,
      processPssKb: processPssKb,
      processPrivateDirtyKb: processPrivateDirtyKb,
      javaHeapKb: javaHeapKb,
      nativeHeapKb: nativeHeapKb,
      deviceManufacturer: deviceManufacturer,
      deviceModel: deviceModel,
      deviceName: deviceName,
      cpuTotalJiffies: cpuTotalJiffies,
      cpuIdleJiffies: cpuIdleJiffies,
    );
  }

  Future<String> signingMaterial() async {
    final value = await _channel.invokeMethod<String>('signingMaterial');
    return value ?? 'test-signing-material';
  }

  Future<String?> importSideloadedModel({required String fileName}) async {
    final raw = await _channel.invokeMethod<Map<Object?, Object?>>('importSideloadedModel', {
      'fileName': fileName,
    });
    return raw?['path'] as String?;
  }

  Future<Uint8List> encryptLocal(Uint8List plaintext) async {
    final encoded = await _channel.invokeMethod<Uint8List>('encryptLocal', plaintext);
    return encoded ?? plaintext;
  }

  DeviceSnapshot _defaultSnapshot() {
    return const DeviceSnapshot(
      available: true,
      batteryPercent: 100,
      isCharging: false,
      thermalState: ThermalState.normal,
      network: NetworkKind.wifi,
      freeStorageMb: 4096,
      withinSchedule: true,
      consentsGranted: ['terms', 'privacy', 'resource_use', 'reward_disclosure'],
    );
  }

  int? _optionalInt(Object? raw) {
    if (raw is int) {
      return raw;
    }
    if (raw is num) {
      return raw.toInt();
    }
    return null;
  }

  List<int> _intList(Object? raw) {
    if (raw is! List) {
      return const [];
    }
    final values = <int>[];
    for (final item in raw) {
      if (item is int) {
        values.add(item);
      } else if (item is num) {
        values.add(item.toInt());
      }
    }
    return values;
  }

  ThermalState _thermal(String? value) {
    return switch (value) {
      'warm' => ThermalState.warm,
      'throttled' => ThermalState.throttled,
      'critical' => ThermalState.critical,
      _ => ThermalState.normal,
    };
  }

  NetworkKind _network(String? value) {
    return switch (value) {
      'wifi' => NetworkKind.wifi,
      'cellular' => NetworkKind.cellular,
      'offline' => NetworkKind.offline,
      _ => NetworkKind.unknown,
    };
  }
}

class NoopWorkerRuntimeChannel extends WorkerRuntimeChannel {
  NoopWorkerRuntimeChannel({
    this.snapshot = const DeviceSnapshot(
      available: true,
      batteryPercent: 100,
      isCharging: true,
      thermalState: ThermalState.normal,
      network: NetworkKind.wifi,
      freeStorageMb: 8192,
      withinSchedule: true,
      consentsGranted: ['terms', 'privacy', 'resource_use', 'reward_disclosure'],
      deviceTotalRamMb: 8192,
      deviceAvailableRamMb: 4096,
      lowMemory: false,
    ),
    this.material = 'test-signing-material',
    this.installedAppVersion,
    this.storePath,
    this.installPrompt = WorkerAppInstallPrompt.installerLaunched,
    this.playUpdate,
  });

  final DeviceSnapshot snapshot;
  final String material;
  final InstalledAppVersion? installedAppVersion;
  final String? storePath;
  final WorkerAppInstallPrompt installPrompt;
  final PlayAppUpdateOffer? playUpdate;
  String? installedApkPath;
  var playUpdateStarts = 0;

  @override
  Future<DeviceSnapshot> readDeviceSnapshot() async => snapshot;

  @override
  Future<List<Map<String, dynamic>>> readProcessExitHistory() async => const [];

  @override
  Future<String> signingMaterial() async => material;

  @override
  Future<String?> importSideloadedModel({required String fileName}) async => null;

  @override
  Future<String?> localStorePath() async => storePath;

  @override
  Future<InstalledAppVersion?> readInstalledAppVersion() async => installedAppVersion;

  @override
  Future<WorkerAppInstallPrompt> installDownloadedApk(String path) async {
    installedApkPath = path;
    return installPrompt;
  }

  @override
  void bindAppInstallResults(void Function(String? message) onFailed) {}

  @override
  Future<PlayAppUpdateOffer?> checkPlayAppUpdate() async => playUpdate;

  @override
  Future<void> startPlayAppUpdate() async {
    playUpdateStarts += 1;
  }

  @override
  void bindPlayAppUpdateResults(void Function(String status) onResult) {}

  @override
  Future<void> startForegroundService({required String assignmentId, required String taskType}) async {}

  @override
  Future<void> allowExecutionWhileLocked() async {}

  @override
  Future<void> startAssignmentWatch() async {}

  @override
  Future<void> stopAssignmentWatch() async {}

  @override
  Future<void> updateForegroundStatus({required int progressMilli, required String detail}) async {}

  @override
  Future<void> stopForegroundService() async {}

  @override
  Future<Uint8List> encryptLocal(Uint8List plaintext) async => plaintext;
}
