import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:background_downloader/background_downloader.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_gemma/flutter_gemma.dart';
import 'package:http/http.dart' as http;

import 'api/worker_account_link_client.dart';
import 'api/worker_api_client.dart';
import 'api/worker_email_auth_client.dart';
import 'api/worker_assignment_models.dart';
import 'api/worker_routes.dart';
import 'config/model_package_config.dart';
import 'config/worker_config.dart';
import 'contracts/worker_error.dart';
import 'models/model_package_manifest.dart';
import 'runtime/model_package_installer.dart';
import 'runtime/model_runtime_manager.dart' show ModelResidencyState;
import 'inference/llm/qwen_task_processor.dart';
import 'inference/llm/summarize_diagnostic_map.dart';
import 'inference/llm/diagnostic/summarize_map_evidence_diagnostic_fixture.dart';
import 'inference/llm/diagnostic/facts_only_experiment.dart';
import 'inference/llm/diagnostic/summarize_map_prompt_variant.dart';
import 'inference/ocr/gemma_multimodal_ocr_engine.dart';
import 'inference/ocr/guarded_ocr_engine.dart';
import 'inference/ocr/fake_ocr_engine.dart';
import 'inference/ocr/ocr_engine.dart';
import 'inference/ocr/paddle_ocr_engine.dart';
import 'inference/ocr/paddle_ocr_installer.dart';
import 'config/worker_model_download_policy.dart';
import 'models/worker_model_catalog.dart';
import 'models/worker_model_download_resolver.dart';
import 'platform/worker_runtime_channel.dart';
import 'runtime/assignment_coordinator.dart';
import 'runtime/assignment_output_upload_coordinator.dart';
import 'runtime/checkpoint_manager.dart';
import 'runtime/dev_mock_inference_adapter.dart';
import 'runtime/device_inference_plan.dart';
import 'runtime/memory_sample.dart';
import 'runtime/worker_inference_gate.dart';
import 'runtime/device_cpu_usage.dart';
import 'runtime/device_snapshot.dart';
import 'runtime/encrypted_store.dart';
import 'runtime/model_admission_policy.dart';
import 'runtime/execution_policy.dart';
import 'runtime/execution_status.dart';
import 'runtime/network_transport.dart';
import 'runtime/gemma_bootstrap.dart';
import 'runtime/gemma_inference_adapter.dart';
import 'runtime/identity_lifecycle_tracer.dart';
import 'runtime/process_lifecycle_coordinator.dart';
import 'runtime/runtime_exceptions.dart';
import 'runtime/runtime_exclusive_group_enforcer.dart';
import 'runtime/inference_adapter.dart';
import 'runtime/storage_pressure_manager.dart';
import 'runtime/switchable_inference_adapter.dart';
import 'runtime/worker_access_token_provider.dart';
import 'runtime/worker_app_update.dart';
import 'runtime/worker_process_memory_telemetry.dart';
import 'runtime/worker_heartbeat_service.dart';
import 'runtime/worker_event_recorder.dart';
import 'runtime/worker_model_events.dart';
import 'runtime/worker_pipeline_log.dart';
import 'runtime/worker_content_diagnostics.dart';
import 'runtime/worker_fibonai_credit_store.dart';
import 'runtime/worker_fibonai_earnings.dart';
import 'runtime/worker_session_lifecycle.dart';
import 'runtime/worker_account_profile_store.dart';
import 'runtime/worker_email_session_store.dart';
import 'runtime/worker_mission_progress_store.dart';
import 'runtime/worker_payout_wallet_store.dart';
import 'runtime/server_clock.dart';
import 'runtime/worker_session_store.dart';
import 'tasks/task_execution_engine.dart';
import 'tasks/task_type_mapper.dart';
import 'runtime/gemma_model_runtime_manager.dart';
import 'runtime/worker_model_installer.dart';

enum ModelInstallPhase { idle, downloading, paused, ready, failed }

/// Default OCR uses the resident Gemma multimodal path; opt in to Paddle ONNX.
abstract final class WorkerOcrBackendPolicy {
  static const usePaddleOcr = bool.fromEnvironment(
    'WORKER_USE_PADDLE_OCR',
    defaultValue: false,
  );
}

class WorkerAppController extends ChangeNotifier {
  WorkerAppController({
    WorkerConfig? config,
    http.Client? httpClient,
    WorkerRuntimeChannel? platform,
    OcrEngine? ocrEngine,
    QwenTaskProcessor? qwenProcessor,
    TaskExecutionEngine? taskEngine,
    StoragePressureManager? storagePressure,
    EncryptedStore? encryptedStore,
  }) : _config = config ?? WorkerConfig.fromEnvironment(),
       _http = httpClient ?? http.Client(),
       _platform = platform ?? WorkerRuntimeChannel(),
       _storagePressure = storagePressure ?? StoragePressureManager(),
       _encryptedStore = encryptedStore ?? InMemoryEncryptedStore() {
    _platform.bindAppInstallResults(_onAppInstallFailed);
    _platform.bindPlayAppUpdateResults(_onPlayAppUpdateResult);
    _exclusiveGroups = RuntimeExclusiveGroupEnforcer();
    _runtimeManager = GemmaModelRuntimeManager(
      exclusiveGroupEnforcer: _exclusiveGroups,
    );
    DeviceInferencePlan.instance.readResidentEngine = () =>
        _runtimeManager.residentIdentity;
    DeviceInferencePlan.instance.readMemorySample = _readMemorySample;
    const inferenceConfig = QwenInferenceConfig();
    _primaryInferenceAdapter = GemmaLiteRtInferenceAdapter(
      runtimeManager: _runtimeManager,
      maxOutputTokens: inferenceConfig.maxOutputTokens,
    );
    _inference = SwitchableInferenceAdapter(_primaryInferenceAdapter);

    _checkpointManager = CheckpointManager(_encryptedStore);
    _qwenProcessor =
        qwenProcessor ??
        QwenTaskProcessor(
          adapter: _primaryInferenceAdapter,
          checkpointManager: _checkpointManager,
          config: inferenceConfig,
          log: (message) =>
              WorkerPipelineLog.info(WorkerPipelineLog.exec, message),
        );
    _ocrEngineRef = OcrEngineRef(
      _wrapOcrEngine(
        ocrEngine ??
            (WorkerOcrBackendPolicy.usePaddleOcr
                ? PaddleOcrEngine()
                : GemmaMultimodalOcrEngine(_qwenProcessor)),
      ),
    );

    _accessTokenProvider = WorkerAccessTokenProvider(
      initialToken: _workerAccessToken,
      readToken: () => _runtimeAccessToken,
    );

    _taskEngine =
        taskEngine ??
        TaskExecutionEngine(
          ocrEngine: _ocrEngineRef,
          qwenProcessor: _qwenProcessor,
          exclusiveGroupEnforcer: _exclusiveGroups,
        );

    _api = WorkerApiClient(
      config: _config,
      httpClient: _http,
      devClaimAssignments: _devClaimAssignments,
      onAudit: ({required method, required path, required status}) {
        WorkerPipelineLog.info(
          WorkerPipelineLog.api,
          '$method $path -> $status',
        );
        _recordApiOutcome(method, path, status);
      },
    );

    _processLifecycle = ProcessLifecycleCoordinator(
      onInvalidateNativeHandles: (_) async {
        _inference.dispose();
        await _qwenProcessor.dispose();
      },
    );

    _sessionStore = WorkerSessionStore(_encryptedStore);
    _payoutWalletStore = WorkerPayoutWalletStore(_encryptedStore);
    _accountProfileStore = WorkerAccountProfileStore(_encryptedStore);
    _emailSessionStore = WorkerEmailSessionStore(_encryptedStore);
    _missionProgressStore = WorkerMissionProgressStore(_encryptedStore);
    _fibonaiCreditStore = WorkerFibonaiCreditStore(_encryptedStore);
    _sessionLifecycle = WorkerSessionLifecycle(
      api: _api,
      store: _sessionStore,
      platform: _platform,
    );

    _coordinator = AssignmentCoordinator(
      api: _api,
      store: _encryptedStore,
      platform: _platform,
      inference: _inference,
      inputLoader: _loadAssignmentInput,
      taskEngine: _taskEngine,
      storagePressure: _storagePressure,
      accessTokenProvider: _accessTokenProvider,
      accessToken: _runtimeAccessToken,
      onStatus: _onExecutionStatus,
      onLog: (message) =>
          WorkerPipelineLog.info(WorkerPipelineLog.exec, message),
      processLifecycle: _processLifecycle,
    );
    _storagePressure.seedDefaultCatalog();
    _refreshHeartbeat();
    _attachEventUploader();
  }

  // ---------------------------------------------------------------------------
  // Diagnostic events (operations Logs page)
  // ---------------------------------------------------------------------------

  void _attachEventUploader() {
    WorkerEventRecorder.instance?.attachUploader(
      canUpload: () => canUploadDiagnosticEvents,
      uploader: (events, idempotencyKey) => _api.uploadAppEvents(
        workerId: _runtimeWorkerId,
        accessToken: _accessTokenProvider.current,
        idempotencyKey: idempotencyKey,
        body: {
          if (installedAppVersionName != null)
            'appVersion': installedAppVersionName,
          'events': [for (final event in events) event.toJson()],
        },
      ),
    );
  }

  /// Uploads start only once the radio is known to be online and a worker
  /// session exists, so an offline phone makes no diagnostic HTTP calls.
  @visibleForTesting
  bool get canUploadDiagnosticEvents =>
      !_disposed &&
      deviceNetwork != NetworkKind.unknown &&
      !isDeviceOffline &&
      _runtimeWorkerId.isNotEmpty &&
      _accessTokenProvider.current.isNotEmpty;

  int get _batteryPercentForEvents => batteryPercent;

  void _recordBatteryThreshold({
    required int previous,
    required int next,
    required bool charging,
  }) {
    const floor = ExecutionPolicy.minimumBatteryPercent;
    if (previous >= floor && next < floor && !charging) {
      WorkerPipelineLog.warn(
        WorkerPipelineLog.device,
        'device.battery.low',
        'Battery below $floor%; worker stops taking work until it recovers',
        attributes: {'batteryPercent': next, 'charging': charging},
      );
    } else if (previous < floor && (next >= floor || charging)) {
      WorkerPipelineLog.success(
        WorkerPipelineLog.device,
        'device.battery.recovered',
        'Battery recovered; worker can take work again',
        attributes: {'batteryPercent': next, 'charging': charging},
      );
    }
  }

  void _recordApiOutcome(String method, String path, int status) {
    if (status < 400 || path.contains('/logs:batch')) {
      return;
    }
    WorkerPipelineLog.event(
      WorkerPipelineLog.api,
      'api.request.failed',
      '$method request failed with HTTP $status',
      level: status >= 500 ? WorkerEventLevel.error : WorkerEventLevel.warn,
      outcome: WorkerEventOutcome.failure,
      errorCode: 'HTTP_$status',
      attributes: {
        'httpMethod': method,
        'httpPath': path,
        'httpStatus': status,
      },
    );
  }

  static Future<WorkerAppController> create() async {
    final platform = WorkerRuntimeChannel();
    EncryptedStore store = InMemoryEncryptedStore();
    try {
      final path = await platform.localStorePath();
      if (path != null && path.isNotEmpty) {
        store = await PersistentEncryptedStore.open(path);
        DeviceInferencePlan.instance.useStore(
          FileAdmissionCacheStore(File('$path/model_admission_cache.json')),
        );
        await WorkerEventRecorder.instance?.useStore(
          FileWorkerEventQueueStore(path),
        );
      }
    } catch (error, stackTrace) {
      WorkerPipelineLog.error(
        WorkerPipelineLog.boot,
        'Persistent store unavailable; using in-memory store',
        error,
        stackTrace,
      );
    }
    return WorkerAppController(platform: platform, encryptedStore: store);
  }

  WorkerConfig _config;

  final http.Client _http;
  final WorkerRuntimeChannel _platform;
  final EncryptedStore _encryptedStore;

  late final WorkerApiClient _api;
  late final SwitchableInferenceAdapter _inference;
  late final GemmaModelRuntimeManager _runtimeManager;
  late final GemmaLiteRtInferenceAdapter _primaryInferenceAdapter;
  late final WorkerAccessTokenProvider _accessTokenProvider;

  late final RuntimeExclusiveGroupEnforcer _exclusiveGroups;
  late final OcrEngineRef _ocrEngineRef;
  Future<bool>? _modelReadyFuture;

  late final CheckpointManager _checkpointManager;
  late final QwenTaskProcessor _qwenProcessor;
  late final TaskExecutionEngine _taskEngine;
  late final AssignmentCoordinator _coordinator;
  late final ProcessLifecycleCoordinator _processLifecycle;
  late final WorkerSessionStore _sessionStore;
  late final WorkerPayoutWalletStore _payoutWalletStore;
  late final WorkerAccountProfileStore _accountProfileStore;
  late final WorkerEmailSessionStore _emailSessionStore;
  late final WorkerMissionProgressStore _missionProgressStore;
  late final WorkerFibonaiCreditStore _fibonaiCreditStore;
  Set<String> _creditedAssignmentIds = {};
  bool _lastUploadIncludedFibonai = false;
  late final WorkerSessionLifecycle _sessionLifecycle;
  final StoragePressureManager _storagePressure;
  WorkerHeartbeatService? _heartbeat;
  final DeviceCpuUsageSampler _cpuUsageSampler = DeviceCpuUsageSampler();
  Timer? _liveHeartbeatTimer;
  bool _heartbeatSendInFlight = false;
  static const _liveHeartbeatInterval = Duration(seconds: 5);

  DevMockInferenceAdapter? _devMockAdapter;

  OcrEngine _wrapOcrEngine(OcrEngine delegate) {
    if (delegate is GuardedOcrEngine) {
      return delegate;
    }
    return GuardedOcrEngine(
      delegate: delegate,
      exclusiveGroups: _exclusiveGroups,
    );
  }

  // ---------------------------------------------------------------------------
  // Runtime state
  // ---------------------------------------------------------------------------

  bool available = true;

  bool backendOnline = false;

  String backendMessage = 'Checking backend...';

  ModelInstallPhase modelPhase = ModelInstallPhase.idle;

  double modelProgress = 0;

  String? modelError;

  /// Set while the signed model package path runs; null on the single-file
  /// download path.
  ModelPackageStage? modelPackageStage;

  int modelBytesDone = 0;

  int modelBytesTotal = 0;

  /// Recent download rate, null until there is a measurement.
  double? modelBytesPerSecond;

  WorkerAppUpdatePhase appUpdatePhase = WorkerAppUpdatePhase.idle;

  String? appUpdateVersionName;

  String? appUpdateNotes;

  bool appUpdateMandatory = false;

  bool appUpdateFromPlay = false;

  String? installedAppVersionName;

  double appUpdateProgress = 0;

  /// Bytes of the APK already stored, including a resumed partial file.
  int appUpdateBytesDone = 0;

  /// Published APK size. Zero until a download starts.
  int appUpdateBytesTotal = 0;

  String? appUpdateError;

  String? appUpdateNotice;

  WorkerAppRelease? _offeredAppRelease;

  bool _appUpdateInFlight = false;

  bool _awaitingInstallPermission = false;

  bool get showsAppUpdateCard =>
      appUpdatePhase != WorkerAppUpdatePhase.idle &&
      (appUpdateFromPlay || appUpdateVersionName != null);

  /// A newer application build blocks the rest of the worker until it is installed.
  bool get blocksAppUntilUpdate => showsAppUpdateCard && appUpdateMandatory;

  WorkerAppUpdatePhase modelUpdatePhase = WorkerAppUpdatePhase.idle;

  String? modelUpdateLabel;

  String? modelUpdateNotes;

  String? modelUpdateError;

  bool modelUpdateNeedsNewerApp = false;

  WorkerModelRelease? _offeredModelRelease;

  String? _installedModelSha256;

  bool get showsModelUpdateCard =>
      modelUpdateLabel != null &&
      modelUpdatePhase != WorkerAppUpdatePhase.idle &&
      !showsModelDownloadProgressCard;

  bool _modelDownloadPauseRequested = false;

  ExecutionStatus executionStatus = const ExecutionStatus(
    phase: ExecutionPhase.idle,
  );

  String? lastPortalTaskId;

  String? lastAssignmentId;

  final AssignmentOutputUploadCoordinator _outputUploadCoordinator =
      AssignmentOutputUploadCoordinator();

  String lastSync = 'never';

  int batteryPercent = 100;

  bool isCharging = false;

  bool isEmulator = false;

  bool isX86Android = false;

  bool usesDevMockInference = false;

  int freeStorageMb = 0;

  bool ocrModelsReady = false;

  String thermalLabel = 'Normal';

  int tasksProcessed = 0;
  int fibonaiBalanceAtomic = 0;
  bool fibonaiBalanceFromServer = false;

  /// Total shown on Home and Earnings. A server ledger replaces the local estimate.
  int get displayedFibonaiAtomic => fibonaiBalanceFromServer
      ? fibonaiBalanceAtomic
      : tasksProcessed * fibonaiPointsPerCompletedTask;

  /// Fibonai points per local day for the earnings chart.
  /// Oldest day first, today last.
  List<double> fibonaiDailyPoints = emptyFibonaiDailyPoints;

  List<WorkerPayoutWalletRecord> payoutWallets = [];
  bool payoutWalletsLoading = false;
  String? payoutWalletNotice;
  bool payoutWalletNoticeIsError = false;

  Future<void> loadPayoutWallets() async {
    if (_disposed) {
      return;
    }
    payoutWalletsLoading = true;
    notifyListeners();
    try {
      payoutWallets = await _payoutWalletStore.readAll();
    } finally {
      payoutWalletsLoading = false;
      if (!_disposed) {
        notifyListeners();
      }
    }
  }

  /// Returns a user-visible validation error, or null on success.
  Future<String?> addPayoutWallet({
    required WorkerPayoutWalletKind kind,
    required String destination,
    required String label,
  }) async {
    if (isDeviceOffline) {
      return 'Connect to the internet to continue.';
    }
    final trimmed = destination.trim();
    if (trimmed.length < 8) {
      return 'Enter a valid payout destination (at least 8 characters).';
    }
    if (trimmed.length > 256) {
      return 'Destination is too long.';
    }
    final record = WorkerPayoutWalletRecord(
      id: 'wallet-${DateTime.now().toUtc().microsecondsSinceEpoch}',
      kind: kind,
      label: label.trim().isEmpty ? kind.label : label.trim(),
      destination: trimmed,
      savedAtUtc: DateTime.now().toUtc(),
    );
    final next = [...payoutWallets, record];
    await _payoutWalletStore.writeAll(next);
    payoutWallets = next;
    payoutWalletNotice = 'Wallet saved on this device only.';
    payoutWalletNoticeIsError = false;
    notifyListeners();
    return null;
  }

  Future<void> removePayoutWallet(String id) async {
    if (isDeviceOffline) {
      return;
    }
    final next = payoutWallets.where((wallet) => wallet.id != id).toList();
    await _payoutWalletStore.writeAll(next);
    payoutWallets = next;
    payoutWalletNotice = 'Wallet removed from this device.';
    payoutWalletNoticeIsError = false;
    notifyListeners();
  }

  WorkerAccountProfile? accountProfile;
  WorkerEmailSession? emailSession;
  bool accountProfileLoading = false;
  String? accountProfileNotice;
  bool accountProfileNoticeIsError = false;

  Future<void> loadAccountProfile() async {
    accountProfileLoading = true;
    notifyListeners();
    try {
      accountProfile = await _accountProfileStore.read();
    } finally {
      accountProfileLoading = false;
      notifyListeners();
    }
  }

  Future<String?> saveAccountProfile({
    required String username,
    required String email,
  }) async {
    final trimmedUsername = username.trim();
    final trimmedEmail = email.trim();
    if (trimmedUsername.length < 2 || trimmedUsername.length > 64) {
      return 'Username must be 2–64 characters.';
    }
    if (!isPlausibleEmail(trimmedEmail)) {
      return 'Enter a valid email address.';
    }
    final profile = WorkerAccountProfile(
      username: trimmedUsername,
      email: trimmedEmail,
      updatedAtUtc: DateTime.now().toUtc(),
    );
    await _accountProfileStore.write(profile);
    accountProfile = profile;
    accountProfileNotice =
        'Saved on this device only. Server sync is not connected yet.';
    accountProfileNoticeIsError = false;
    notifyListeners();
    return null;
  }

  bool get emailSignedIn {
    final session = emailSession;
    return session != null && session.isActiveAt(ServerClock.now());
  }

  /// Scripted worker credentials skip the email gate. Everyone else must sign in.
  bool get needsEmailSignIn => !hasManualCredentials && !emailSignedIn;

  Future<void> loadEmailSession() async {
    final stored = await _emailSessionStore.read();
    if (stored == null || !stored.isActiveAt(ServerClock.now())) {
      if (stored != null) {
        await _emailSessionStore.clear();
      }
      emailSession = null;
      return;
    }
    emailSession = stored;
    accountProfile ??= await _accountProfileStore.read();
    await _recordDailyMissionForSignIn(notify: false);
  }

  /// Step one of sign-up: the server emails a code and creates nothing yet.
  Future<({String? error, WorkerEmailCodeIssue? challenge})> signUpWithEmail({
    required String email,
  }) async {
    if (isDeviceOffline) {
      return (error: 'Connect to the internet to continue.', challenge: null);
    }
    final address = email.trim();
    if (!isPlausibleEmail(address)) {
      return (error: 'Enter a valid email address.', challenge: null);
    }
    try {
      final challenge = await _emailAuthClient().signUp(email: address);
      return (error: null, challenge: challenge);
    } on WorkerEmailAuthException catch (error) {
      return (error: error.message, challenge: null);
    }
  }

  /// Step two of sign-up: the emailed code confirms the address. Still no account.
  Future<({String? error, String? signupToken})> confirmEmailSignUp({
    required String email,
    required String challengeId,
    required String code,
  }) async {
    if (isDeviceOffline) {
      return (error: 'Connect to the internet to continue.', signupToken: null);
    }
    final address = email.trim();
    final submitted = code.trim();
    if (!isPlausibleEmail(address)) {
      return (error: 'Enter a valid email address.', signupToken: null);
    }
    if (!RegExp(r'^\d{6}$').hasMatch(submitted)) {
      return (error: 'Enter the 6-digit code.', signupToken: null);
    }
    try {
      final token = await _emailAuthClient().verifySignUp(
        email: address,
        challengeId: challengeId,
        code: submitted,
      );
      return (error: null, signupToken: token);
    } on WorkerEmailAuthException catch (error) {
      return (error: error.message, signupToken: null);
    }
  }

  /// Step three of sign-up: the chosen password creates the account and signs in.
  Future<String?> completeEmailSignUp({
    required String email,
    required String signupToken,
    required String password,
    required String confirmPassword,
  }) {
    if (isDeviceOffline) {
      return Future.value('Connect to the internet to continue.');
    }
    if (password.length < WorkerEmailAuthClient.minPasswordLength) {
      return Future.value('Use a password of at least 8 characters.');
    }
    if (password != confirmPassword) {
      return Future.value('Passwords do not match.');
    }
    final address = email.trim();
    return _openEmailSession(
      () => _emailAuthClient().completeSignUp(
        email: address,
        signupToken: signupToken,
        password: password,
      ),
      email: address,
    );
  }

  Future<String?> signInWithEmailPassword({
    required String email,
    required String password,
  }) {
    if (isDeviceOffline) {
      return Future.value('Connect to the internet to continue.');
    }
    final address = email.trim();
    if (!isPlausibleEmail(address)) {
      return Future.value('Enter a valid email address.');
    }
    if (password.isEmpty) {
      return Future.value('Enter your password.');
    }
    return _openEmailSession(
      () => _emailAuthClient().signInWithPassword(
        email: address,
        password: password,
      ),
      email: address,
    );
  }

  Future<({String? error, WorkerEmailCodeIssue? challenge})>
  requestEmailSignInCode(String email) async {
    if (isDeviceOffline) {
      return (error: 'Connect to the internet to continue.', challenge: null);
    }
    final address = email.trim();
    if (!isPlausibleEmail(address)) {
      return (error: 'Enter a valid email address.', challenge: null);
    }
    try {
      final challenge = await _emailAuthClient().requestCode(address);
      return (error: null, challenge: challenge);
    } on WorkerEmailAuthException catch (error) {
      return (error: error.message, challenge: null);
    }
  }

  Future<String?> verifyEmailSignInCode({
    required String email,
    required String challengeId,
    required String code,
  }) {
    if (isDeviceOffline) {
      return Future.value('Connect to the internet to continue.');
    }
    final address = email.trim();
    final submitted = code.trim();
    if (!isPlausibleEmail(address)) {
      return Future.value('Enter a valid email address.');
    }
    if (!RegExp(r'^\d{6}$').hasMatch(submitted)) {
      return Future.value('Enter the 6-digit code.');
    }
    return _openEmailSession(
      () => _emailAuthClient().verifyCode(
        email: address,
        challengeId: challengeId,
        code: submitted,
      ),
      email: address,
    );
  }

  Future<void> signOutEmail() async {
    if (isDeviceOffline) {
      return;
    }
    final session = emailSession;
    emailSession = null;
    accountProfile = null;
    accountProfileNotice = null;
    stopAutoAssignmentLoop();
    notifyListeners();
    await _emailSessionStore.clear();
    await _accountProfileStore.clear();
    try {
      await _emailAuthClient().logout(
        sessionCookie: session?.sessionCookie,
        csrfToken: session?.csrfToken,
      );
    } catch (error) {
      _logTask('Email sign-out request failed: $error');
    }
  }

  WorkerEmailAuthClient _emailAuthClient() {
    return WorkerEmailAuthClient(
      baseUrl: _config.apiGatewayBaseUrl,
      httpClient: _http,
    );
  }

  Future<String?> _openEmailSession(
    Future<WorkerEmailAuthResult> Function() request, {
    required String email,
  }) async {
    final WorkerEmailAuthResult result;
    try {
      result = await request();
    } on WorkerEmailAuthException catch (error) {
      return error.message;
    }
    final existing = accountProfile;
    final normalized = email.trim().toLowerCase();
    final username =
        existing != null && existing.email.trim().toLowerCase() == normalized
        ? existing.username
        : usernameFromEmail(normalized);
    final profile = WorkerAccountProfile(
      username: username,
      email: normalized,
      updatedAtUtc: DateTime.now().toUtc(),
    );
    final session = WorkerEmailSession(
      email: normalized,
      sessionPublicId: result.sessionPublicId,
      expiresAtUtc: result.expiresAtUtc,
      sessionCookie: result.sessionCookie,
      csrfToken: result.csrfToken,
    );
    await _accountProfileStore.write(profile);
    await _emailSessionStore.write(session);
    accountProfile = profile;
    emailSession = session;
    accountProfileNotice = null;
    accountProfileNoticeIsError = false;
    await _recordDailyMissionForSignIn(notify: false);
    notifyListeners();
    if (!_disposed) {
      unawaited(_continueAfterEmailSignIn());
    }
    return null;
  }

  Future<void> _continueAfterEmailSignIn() async {
    if (_disposed || needsEmailSignIn) {
      return;
    }
    if (!workerEnrolled && !hasManualCredentials) {
      await _ensureWorkerSession();
    }
    await _linkDeviceToAccount();
    if (_disposed || needsEmailSignIn || !available) {
      return;
    }
    startAutoAssignmentLoop();
  }

  /// Links this phone to the signed-in app account so its task earnings and
  /// admin grants show as one account balance. Failure keeps the device balance.
  Future<void> _linkDeviceToAccount() async {
    final cookie = emailSession?.sessionCookie;
    final token = _accessTokenProvider.current;
    if (_disposed ||
        needsEmailSignIn ||
        cookie == null ||
        cookie.isEmpty ||
        token.isEmpty) {
      return;
    }
    try {
      final account = await WorkerAccountLinkClient(
        endpoint: _config.resolve('/v1/worker/account-link'),
        httpClient: _http,
      ).link(accessToken: token, sessionCookie: cookie);
      final points = fibonaiDisplayPoints({'account': account});
      if (points != null && !_disposed) {
        fibonaiBalanceAtomic = points;
        fibonaiBalanceFromServer = true;
        notifyListeners();
      }
    } catch (error) {
      _logTask('Account link unavailable: $error');
    }
  }

  /// Validates input locally; does not persist secrets. Returns an error
  /// message, or null when validation passed but the server rejected the call.
  Set<String> acknowledgedMissionIds = {};
  String? dailyMissionDay;

  bool get isDailyMissionCompletedToday =>
      dailyMissionDay == workerLocalCalendarDay(DateTime.now());

  Future<void> loadMissionProgress() async {
    acknowledgedMissionIds = await _missionProgressStore
        .readCompletedMissionIds();
    dailyMissionDay = await _missionProgressStore.readDailyMissionDay();
    notifyListeners();
  }

  Future<void> _recordDailyMissionForSignIn({required bool notify}) async {
    if (!emailSignedIn || _disposed) {
      return;
    }
    final day = workerLocalCalendarDay(DateTime.now());
    if (dailyMissionDay == day) {
      return;
    }
    dailyMissionDay = day;
    await _missionProgressStore.writeDailyMissionDay(day);
    if (notify && !_disposed) {
      notifyListeners();
    }
  }

  Future<void> loadFibonaiCredits() async {
    _creditedAssignmentIds = await _fibonaiCreditStore
        .readCreditedAssignmentIds();
    tasksProcessed = _creditedAssignmentIds.length;
    if (!_disposed) {
      notifyListeners();
    }
  }

  void _applyServerFibonai(String body) {
    _lastUploadIncludedFibonai = false;
    try {
      final decoded = jsonDecode(body);
      if (decoded is! Map) {
        return;
      }
      final fibonai = decoded['fibonai'];
      if (fibonai is! Map) {
        return;
      }
      _adoptFibonaiBalance(fibonai, fromUpload: true);
    } catch (_) {
      return;
    }
  }

  void _adoptFibonaiBalance(
    Map<dynamic, dynamic> fibonai, {
    required bool fromUpload,
  }) {
    if (fibonai['knownDevice'] != true) {
      return;
    }
    final tasks = fibonai['tasksCompleted'];
    if (tasks is int && tasks >= 0) {
      tasksProcessed = tasks;
    }
    final points = fibonaiDisplayPoints(fibonai);
    if (points != null) {
      fibonaiBalanceAtomic = points;
      fibonaiBalanceFromServer = true;
    }
    if (fromUpload && fibonaiBalanceOwnsLedger(fibonai)) {
      _lastUploadIncludedFibonai = true;
    }
    final daily = fibonaiDailyPointsFromBalance(fibonai, now: DateTime.now());
    if (daily != null) {
      fibonaiDailyPoints = daily;
    }
  }

  Future<void> refreshFibonaiFromServer() async {
    final deviceId = _runtimeDeviceId;
    if (deviceId == null || deviceId.isEmpty || _disposed) {
      return;
    }
    try {
      final response = await _http
          .get(_config.resolve('/v1/dev/worker/devices/$deviceId/fibonai'))
          .timeout(const Duration(seconds: 5));
      if (response.statusCode != 200) {
        return;
      }
      final decoded = jsonDecode(response.body);
      if (decoded is! Map) {
        return;
      }
      _adoptFibonaiBalance(decoded, fromUpload: false);
      if (!_disposed) {
        notifyListeners();
      }
    } catch (error) {
      _logTask('Fibonai balance unavailable: $error');
    }
  }

  Future<void> _creditCompletedAssignment(String assignmentId) async {
    if (assignmentId.isEmpty || _creditedAssignmentIds.contains(assignmentId)) {
      return;
    }
    _creditedAssignmentIds = {..._creditedAssignmentIds, assignmentId};
    tasksProcessed = _creditedAssignmentIds.length;
    fibonaiBalanceAtomic += fibonaiPointsPerCompletedTask;
    fibonaiDailyPoints = addFibonaiPointsToday(
      fibonaiDailyPoints,
      fibonaiPointsPerCompletedTask,
    );
    await _fibonaiCreditStore.writeCreditedAssignmentIds(
      _creditedAssignmentIds,
    );
  }

  bool isMissionAcknowledged(String missionId) {
    return acknowledgedMissionIds.contains(missionId);
  }

  Future<void> acknowledgeMission(String missionId) async {
    if (isDeviceOffline || acknowledgedMissionIds.contains(missionId)) {
      return;
    }
    acknowledgedMissionIds = {...acknowledgedMissionIds, missionId};
    await _missionProgressStore.writeCompletedMissionIds(
      acknowledgedMissionIds,
    );
    notifyListeners();
  }

  Future<String?> requestPasswordChange({
    required String currentPassword,
    required String newPassword,
    required String confirmPassword,
  }) async {
    if (isDeviceOffline) {
      return 'Connect to the internet to continue.';
    }
    if (currentPassword.isEmpty) {
      return 'Enter your current password.';
    }
    final validation = validateNewPassword(
      newPassword: newPassword,
      confirmPassword: confirmPassword,
    );
    if (validation != null) {
      return validation;
    }
    // No worker account password API on the gateway yet.
    return 'Worker account password change is not connected to the server yet.';
  }

  // ---------------------------------------------------------------------------
  // Configuration
  // ---------------------------------------------------------------------------

  @visibleForTesting
  Duration assignmentPollInterval = const Duration(seconds: 2);

  static const _assignmentLongPollSeconds = 20;

  /// A poll that has not reached execution by this age is stuck.
  /// Longer than the long-poll HTTP timeout (wait + 15s).
  static const _assignmentAttemptStall = Duration(seconds: 50);

  /// Dev Mock is now explicit.
  ///
  /// It is NOT automatically enabled on x86.
  ///
  /// Enable with:
  ///
  /// --dart-define=WORKER_USE_DEV_MOCK=true
  ///
  static const _devMockRequested = bool.fromEnvironment(
    'WORKER_USE_DEV_MOCK',
    defaultValue: false,
  );

  /// Dev workers join the pool that receives tasks at random.
  static const _devClaimAssignments = bool.fromEnvironment(
    'EDGEMINT_DEV_CLAIM_ASSIGNMENTS',
    defaultValue: true,
  );

  static const _workerId = String.fromEnvironment(
    'EDGEMINT_WORKER_ID',
    defaultValue: '',
  );

  static const _workerAccessToken = String.fromEnvironment(
    'EDGEMINT_WORKER_ACCESS_TOKEN',
    defaultValue: '',
  );

  String _runtimeWorkerId = _workerId;
  String? _runtimeDeviceId;
  String _runtimeAccessToken = _workerAccessToken;
  DateTime? _runtimeTokenExpiresAt;
  bool workerEnrolled = false;
  String? enrollmentMessage;
  int _lastHeartbeatSequence = 0;
  bool _enrollmentPermanentlyBlocked = false;
  DateTime? _nextEnrollmentAttemptAt;
  int _enrollmentAttempts = 0;
  Timer? _enrollmentRetryTimer;

  static const _maxEnrollmentRetries = 5;

  int _assignmentLoopGeneration = 0;
  bool _assignmentLoopWanted = false;
  bool _assignmentLoopActive = false;
  int _pollEpoch = 0;
  DateTime? _lastAssignmentLoopBeat;
  DateTime? _processingAssignmentSince;
  final ConnectivitySession _connectivity = ConnectivitySession();
  Timer? _deviceNetworkTimer;
  bool _deviceNetworkPollInFlight = false;
  static const _deviceNetworkInterval = Duration(seconds: 2);

  /// Last radio reading. Unknown until the first successful probe.
  NetworkKind deviceNetwork = NetworkKind.unknown;

  bool get isDeviceOffline => deviceNetwork == NetworkKind.offline;

  ConnectivityState get connectivityState => _connectivity.state;

  void startDeviceNetworkWatch() {
    if (_disposed || _deviceNetworkTimer != null) {
      return;
    }
    unawaited(refreshDeviceNetwork());
    _deviceNetworkTimer = Timer.periodic(_deviceNetworkInterval, (_) {
      unawaited(refreshDeviceNetwork());
    });
  }

  Future<void> refreshDeviceNetwork() async {
    if (_disposed || _deviceNetworkPollInFlight) {
      return;
    }
    _deviceNetworkPollInFlight = true;
    try {
      final snapshot = await _platform.readDeviceSnapshot();
      _applyDeviceNetwork(snapshot.network);
    } catch (_) {
      // A failed probe is not proof the radio is off.
    } finally {
      _deviceNetworkPollInFlight = false;
    }
  }

  void _applyDeviceNetwork(NetworkKind next) {
    if (deviceNetwork == next) {
      return;
    }
    final wasOffline = isDeviceOffline;
    final previous = deviceNetwork;
    deviceNetwork = next;
    if (next == NetworkKind.offline) {
      _logTask(
        'Device network offline — worker actions paused',
        phase: WorkerPipelineLog.boot,
      );
      WorkerPipelineLog.warn(
        WorkerPipelineLog.network,
        'network.offline',
        'Device network offline; worker actions paused',
        attributes: {'fromState': previous.name, 'toState': next.name},
      );
    } else if (wasOffline) {
      _logTask('Device network restored', phase: WorkerPipelineLog.boot);
      WorkerPipelineLog.success(
        WorkerPipelineLog.network,
        'network.restored',
        'Device network restored',
        attributes: {'fromState': previous.name, 'toState': next.name},
      );
      unawaited(WorkerEventRecorder.instance?.flush());
    }
    if (!_disposed) {
      notifyListeners();
    }
    if (wasOffline && !isDeviceOffline && available && !_disposed) {
      unawaited(_platform.startAssignmentWatch());
      _kickAssignmentLoopIfStalled();
    }
  }

  @visibleForTesting
  int get debugAssignmentLoopGeneration => _assignmentLoopGeneration;

  /// A session that is already sending heartbeats. The enrolled flag can be
  /// false after a later enrollment error while this token still works.
  bool get _hasLiveWorkerSession =>
      hasManualCredentials ||
      workerEnrolled ||
      (_runtimeWorkerId.isNotEmpty && _runtimeAccessToken.isNotEmpty);

  @visibleForTesting
  void debugAdoptLiveSession({
    required String workerId,
    required String accessToken,
  }) {
    _runtimeWorkerId = workerId;
    updateWorkerAccessToken(accessToken);
  }

  @visibleForTesting
  void debugHeartbeatTick() {
    _kickAssignmentLoopIfStalled();
  }

  String get workerId => _runtimeWorkerId;

  String? get deviceId => _runtimeDeviceId;

  bool get hasManualCredentials =>
      _workerId.isNotEmpty && _workerAccessToken.isNotEmpty;

  void _applyWorkerSession(WorkerSessionRecord session) {
    _runtimeWorkerId = session.workerId;
    _runtimeDeviceId = session.deviceId;
    _runtimeAccessToken = session.accessToken;
    _runtimeTokenExpiresAt = session.expiresAt;
    _lastHeartbeatSequence = session.lastHeartbeatSequence;
    _accessTokenProvider.update(session.accessToken);
    workerEnrolled = true;
    enrollmentMessage = null;
    _refreshHeartbeat();
  }

  void updateWorkerAccessToken(String token) {
    _runtimeAccessToken = token;
    _accessTokenProvider.update(token);
    _refreshHeartbeat();
    notifyListeners();
  }

  void _refreshHeartbeat() {
    final token = _accessTokenProvider.current;
    if (_runtimeWorkerId.isNotEmpty && token.isNotEmpty) {
      _heartbeat ??= WorkerHeartbeatService(
        api: _api,
        workerId: _runtimeWorkerId,
        accessToken: token,
        initialSequence: _lastHeartbeatSequence,
      );
      _heartbeat!.updateCredentials(
        workerId: _runtimeWorkerId,
        accessToken: token,
      );
      _heartbeat!.resetSequence(_lastHeartbeatSequence);
      _ensureLiveHeartbeat();
      return;
    }
    _heartbeat = null;
    _stopLiveHeartbeat();
  }

  void _ensureLiveHeartbeat() {
    if (_disposed || !available || _heartbeat == null) {
      _stopLiveHeartbeat();
      return;
    }
    if (_liveHeartbeatTimer != null) {
      return;
    }
    _liveHeartbeatTimer = Timer.periodic(_liveHeartbeatInterval, (_) {
      unawaited(_sendHeartbeatIfConfigured());
      _kickAssignmentLoopIfStalled();
    });
    unawaited(_sendHeartbeatIfConfigured());
  }

  void _stopLiveHeartbeat() {
    _liveHeartbeatTimer?.cancel();
    _liveHeartbeatTimer = null;
  }

  Future<void> _persistHeartbeatSequence(int sequence) async {
    if (sequence <= _lastHeartbeatSequence) {
      return;
    }
    _lastHeartbeatSequence = sequence;
    final session = await _sessionStore.readSession();
    if (session == null || session.workerId != _runtimeWorkerId) {
      return;
    }
    await _sessionStore.writeSession(
      session.copyWith(lastHeartbeatSequence: sequence),
    );
  }

  bool _disposed = false;

  bool _processingAssignment = false;

  // ---------------------------------------------------------------------------
  // Getters
  // ---------------------------------------------------------------------------

  bool get isAutoAssigning => available && backendOnline && !_disposed;

  bool get isGemmaReady => modelPhase == ModelInstallPhase.ready;

  bool get isGemmaDownloading => modelPhase == ModelInstallPhase.downloading;

  bool get isGemmaDownloadPaused => modelPhase == ModelInstallPhase.paused;

  /// Pause was tapped and the transfer has not left `downloading` yet.
  bool get isGemmaDownloadPausePending =>
      _modelDownloadPauseRequested &&
      modelPhase == ModelInstallPhase.downloading;

  bool get showsModelDownloadProgressCard =>
      isGemmaDownloading || isGemmaDownloadPaused;

  bool get canStartGemmaDownload => modelPhase != ModelInstallPhase.downloading;

  void pauseGemmaModelDownload() {
    if (isDeviceOffline ||
        modelPhase != ModelInstallPhase.downloading ||
        _modelDownloadPauseRequested) {
      return;
    }
    _modelDownloadPauseRequested = true;
    _logTask('Model download pause requested');
    notifyListeners();
  }

  bool get canAcceptAssignments =>
      WorkerInferenceGate.instance.acceptsWork &&
      !isDeviceOffline &&
      backendOnline &&
      !isGemmaDownloading &&
      available &&
      (usesDevMockInference || isGemmaReady) &&
      _hasLiveWorkerSession;

  bool get canPollAssignments => canAcceptAssignments;

  bool get mapEvidenceDiagnosticArmed => SummarizeDiagnosticMap.armed;

  /// Isolated Map evidence diagnostic — never uploads assignment output.
  Future<SummarizeMapEvidenceDiagnosticResult>
  runIsolatedMapEvidenceDiagnostic({
    SummarizeMapEvidenceDiagnosticFixtureId fixtureId =
        SummarizeMapEvidenceDiagnosticFixtureId.baselineFactLines,
  }) async {
    SummarizeDiagnosticMap.assertArmedOrThrow();
    final result = await _withDiagnosticModelLock(() async {
      await ensureModelReady();
      final signingMaterial = await _platform.signingMaterial();
      _logTask(
        '[DIAGNOSTIC MAP EVIDENCE] starting isolated run '
        'fixture=${fixtureId.logLabel} '
        '(does not complete or upload a portal assignment)',
        phase: WorkerPipelineLog.exec,
      );
      return _qwenProcessor.runIsolatedMapEvidenceDiagnostic(
        signingKey: signingMaterial,
        fixtureId: fixtureId,
      );
    });
    if (result.promptVariant == SummarizeMapPromptVariant.factsOnly) {
      final snapshot = result.factsSnapshot;
      if (snapshot == null) {
        _factsOnlySnapshots.remove(fixtureId);
      } else {
        _factsOnlySnapshots[fixtureId] = snapshot;
      }
    }
    _logTask(
      '[DIAGNOSTIC MAP EVIDENCE] finished runId=${result.runId} '
      'fixture=${result.fixtureId.logLabel} '
      'variant=${result.promptVariant.logLabel} '
      'stage=${result.inferenceStage} truncated=${result.truncated} '
      'stopReason=${result.stopReason} firstPassSuccess=${result.firstPassSuccess} '
      'repairedSuccess=${result.repairedSuccess} '
      'correctiveInferenceCalls=${result.correctiveInferenceCalls}',
      phase: WorkerPipelineLog.exec,
    );
    return result;
  }

  final Map<
    SummarizeMapEvidenceDiagnosticFixtureId,
    FactsOnlyExtractionSnapshot
  >
  _factsOnlySnapshots = {};

  bool get factsOnlyDiagnosticSelected =>
      SummarizeDiagnosticMap.armed &&
      SummarizeDiagnosticMap.promptVariant ==
          SummarizeMapPromptVariant.factsOnly;

  /// Latest accepted facts-only extraction not yet classified, if any.
  FactsOnlyExtractionSnapshot? classifiableFactsSnapshot(
    SummarizeMapEvidenceDiagnosticFixtureId fixtureId,
  ) {
    final snapshot = _factsOnlySnapshots[fixtureId];
    if (snapshot == null || snapshot.classificationStarted) {
      return null;
    }
    return snapshot;
  }

  /// Facts-only Step 2 on the fixture's latest accepted extraction; never uploads.
  Future<FactsClassificationDiagnosticResult>
  runFactsOnlyClassificationDiagnostic({
    required SummarizeMapEvidenceDiagnosticFixtureId fixtureId,
  }) async {
    SummarizeDiagnosticMap.assertArmedOrThrow();
    final snapshot = classifiableFactsSnapshot(fixtureId);
    if (snapshot == null) {
      throw WorkerError(
        code: WorkerErrorCode.invalidTask,
        message:
            'No accepted, unclassified facts-only extraction for '
            '${fixtureId.logLabel}; run facts-only extraction first',
        retryable: false,
        stage: WorkerTaskStage.validation,
      );
    }
    final result = await _withDiagnosticModelLock(() async {
      await ensureModelReady();
      final signingMaterial = await _platform.signingMaterial();
      _logTask(
        '[DIAGNOSTIC FACTS CLASSIFICATION] starting '
        'experimentId=${snapshot.experimentId} '
        'extractionRunId=${snapshot.extractionRunId} '
        '(does not complete or upload a portal assignment)',
        phase: WorkerPipelineLog.exec,
      );
      return _qwenProcessor.runFactsOnlyClassificationDiagnostic(
        signingKey: signingMaterial,
        snapshot: snapshot,
      );
    });
    _logTask(
      '[DIAGNOSTIC FACTS CLASSIFICATION] finished '
      'classificationRunId=${result.classificationRunId} '
      'firstPassSuccess=${result.firstPassSuccess} '
      'repairedSuccess=${result.repairedSuccess} '
      'correctiveCallsExperimentTotal=${result.correctiveCallsExperimentTotal}',
      phase: WorkerPipelineLog.exec,
    );
    return result;
  }

  /// Holds the model for one opt-in diagnostic. A busy production task is refused.
  Future<T> holdInferenceExclusive<T>(Future<T> Function() body) {
    return _withDiagnosticModelLock(body);
  }

  /// Holds the assignment-processing flag so polling cannot start a model run
  /// while a diagnostic uses the model, and rejects overlapping diagnostics.
  Future<T> _withDiagnosticModelLock<T>(Future<T> Function() body) async {
    if (_processingAssignment || _isBusyExecuting) {
      throw WorkerError(
        code: WorkerErrorCode.invalidTask,
        message: 'Model is busy with another assignment or diagnostic run',
        retryable: true,
        stage: WorkerTaskStage.validation,
      );
    }
    _processingAssignment = true;
    try {
      return await body();
    } finally {
      _processingAssignment = false;
    }
  }

  bool get requiresHuggingFaceToken => false;

  bool get _isBusyExecuting => switch (executionStatus.phase) {
    ExecutionPhase.preparing ||
    ExecutionPhase.running ||
    ExecutionPhase.checkpointing ||
    ExecutionPhase.submitting ||
    ExecutionPhase.cleaningUp => true,
    _ => false,
  };

  // ---------------------------------------------------------------------------
  // Logging
  // ---------------------------------------------------------------------------

  void _logTask(String message, {String phase = WorkerPipelineLog.boot}) {
    WorkerPipelineLog.info(phase, message);
  }

  static const _verboseTaskLogs = bool.fromEnvironment(
    'WORKER_VERBOSE_TASK_LOGS',
    defaultValue: false,
  );

  String _preview(String value, {int maxLength = 300}) {
    final normalized = value.replaceAll('\n', ' ');

    if (normalized.length <= maxLength) {
      return normalized;
    }

    return '${normalized.substring(0, maxLength)}...';
  }

  void _logError(
    String message,
    Object error, [
    StackTrace? stackTrace,
    String phase = WorkerPipelineLog.boot,
  ]) {
    WorkerPipelineLog.error(phase, message, error, stackTrace);
  }

  // ---------------------------------------------------------------------------
  // Bootstrap
  // ---------------------------------------------------------------------------

  Future<void> bootstrap() async {
    await refreshDeviceNetwork();
    startDeviceNetworkWatch();
    _logTask('Worker bootstrap started', phase: WorkerPipelineLog.boot);

    await _platform.setConsentsGranted(const [
      'terms',
      'privacy',
      'resource_use',
      'reward_disclosure',
    ]);

    if (!isDeviceOffline) {
      await _resolveBackendUrl();
    }

    await _refreshBackendHealth();
    _rememberInstalledAppVersion(await _platform.readInstalledAppVersion());

    await loadAccountProfile();
    await loadEmailSession();

    if (backendOnline) {
      if (!needsEmailSignIn) {
        await _ensureWorkerSession();
        await _renewLoginOnEntry();
        await _linkDeviceToAccount();
      }
      await refreshAppUpdate();
    }

    await _refreshDeviceReadiness();

    await loadPayoutWallets();
    await loadMissionProgress();
    await loadFibonaiCredits();
    await refreshFibonaiFromServer();

    try {
      await ensureModelReady();
    } catch (error, stackTrace) {
      _logError('Model check failed', error, stackTrace);

      if (!usesDevMockInference &&
          modelPhase != ModelInstallPhase.downloading &&
          modelPhase != ModelInstallPhase.paused) {
        modelPhase = ModelInstallPhase.idle;
      }
    }

    if (SummarizeDiagnosticMap.invokeAtStartup) {
      try {
        await runIsolatedMapEvidenceDiagnostic(
          fixtureId: SummarizeDiagnosticMap.defaultFixtureId,
        );
      } catch (error, stackTrace) {
        _logError(
          'SUMMARIZE_DIAGNOSTIC_INVOKE_AT_STARTUP failed',
          error,
          stackTrace,
        );
      }
    }

    notifyListeners();

    if (available) {
      unawaited(_platform.allowExecutionWhileLocked());
      unawaited(_platform.startAssignmentWatch());
      if (WorkerAssignmentLoopGate.mayStart(
        available: available,
        authenticated: hasManualCredentials || workerEnrolled,
      )) {
        startAutoAssignmentLoop();
      } else {
        _logTask(
          'Auto-assignment loop not started — worker auth is not valid',
          phase: WorkerPipelineLog.assign,
        );
      }
    }

    _logTask(
      'Worker bootstrap completed: '
      'model=${WorkerModelCatalog.displayName}, '
      'phase=$modelPhase, '
      'emulator=$isEmulator, '
      'x86=$isX86Android, '
      'mock=$usesDevMockInference',
    );
  }

  Future<void> refreshAppUpdate() async {
    if (_disposed || _appUpdateInFlight) {
      return;
    }
    try {
      final installed = await _platform.readInstalledAppVersion();
      if (_disposed) {
        return;
      }
      _rememberInstalledAppVersion(installed);
      final playFuture = _platform.checkPlayAppUpdate();
      Object? catalogError;
      Map<String, dynamic>? payload;
      try {
        payload = await _api.fetchWorkerAppRelease();
      } catch (error, stackTrace) {
        catalogError = error;
        _logError('App update check failed', error, stackTrace);
      }
      final play = await playFuture;
      if (_disposed) {
        return;
      }
      if (play != null && play.available) {
        _offerPlayAppUpdate(play);
        if (payload == null) {
          _clearModelUpdateOffer();
        } else {
          await _applyPublishedModelUpdate(payload, installed);
        }
        if (!_disposed) {
          notifyListeners();
        }
        return;
      }
      if (catalogError != null) {
        return;
      }
      if (payload == null) {
        _clearAppUpdateOffer();
        _clearModelUpdateOffer();
        await _deleteDownloadedAppUpdate();
        return;
      }
      appUpdateFromPlay = false;
      _installedModelSha256 ??= await _readInstalledModelSha();
      final decision = decideWorkerUpdates(
        catalog: WorkerUpdateCatalog.fromJson(payload),
        installedApp: installed,
        installedModelSha256: _installedModelSha256,
        modelReady: isGemmaReady,
      );
      if (decision.application == null) {
        _clearAppUpdateOffer();
        await _deleteDownloadedAppUpdate();
      } else {
        final release = decision.application!;
        _offeredAppRelease = release;
        appUpdateVersionName = release.versionName;
        appUpdateNotes = release.notes;
        appUpdateMandatory = true;
        appUpdatePhase = WorkerAppUpdatePhase.available;
        appUpdateError = null;
        appUpdateProgress = 0;
        appUpdateBytesDone = 0;
        appUpdateBytesTotal = 0;
      }
      if (decision.model == null) {
        _clearModelUpdateOffer();
      } else {
        _rememberModelUpdate(decision.model!);
      }
      notifyListeners();
    } catch (error, stackTrace) {
      _logError('App update check failed', error, stackTrace);
    }
  }

  Future<void> installOfferedAppUpdate() async {
    if (_disposed || _appUpdateInFlight || isDeviceOffline) {
      return;
    }
    if (appUpdateFromPlay) {
      await _installPlayAppUpdate();
      return;
    }
    final release = _offeredAppRelease;
    if (release == null) {
      if (appUpdateVersionName != null) {
        appUpdatePhase = WorkerAppUpdatePhase.failed;
        appUpdateError =
            'Update details are unavailable. Refresh and try again.';
        notifyListeners();
      }
      return;
    }

    _appUpdateInFlight = true;
    appUpdatePhase = WorkerAppUpdatePhase.downloading;
    appUpdateProgress = 0;
    appUpdateBytesDone = 0;
    appUpdateBytesTotal = release.sizeBytes;
    appUpdateError = null;
    appUpdateNotice = null;
    notifyListeners();
    var lastPercent = -1;
    try {
      final root = await _platform.localStorePath();
      if (_disposed) {
        return;
      }
      if (root == null || root.isEmpty) {
        throw const WorkerAppUpdateException('UPDATE_DIRECTORY_UNAVAILABLE');
      }
      final directory = Directory('$root${Platform.pathSeparator}app-updates');
      final savedBytes = await savedWorkerAppUpdateBytes(directory);
      if (savedBytes > 0 && savedBytes < release.sizeBytes && !_disposed) {
        appUpdateBytesDone = savedBytes;
        appUpdateProgress = savedBytes / release.sizeBytes;
        notifyListeners();
      }
      final cached = await verifiedWorkerAppUpdateFile(
        directory: directory,
        release: release,
      );
      final File file;
      if (cached != null) {
        file = cached;
        appUpdateBytesDone = release.sizeBytes;
        appUpdateProgress = 1;
        notifyListeners();
      } else {
        file = await downloadWorkerAppRelease(
          config: _config,
          release: release,
          destinationDirectory: directory,
          client: _http,
          onProgress: (written, total) {
            if (_disposed) {
              return;
            }
            final percent = total <= 0 ? 0 : (written * 100 ~/ total);
            if (percent == lastPercent && written != total) {
              return;
            }
            lastPercent = percent;
            appUpdateBytesDone = written;
            appUpdateBytesTotal = total;
            appUpdateProgress = total <= 0 ? 0 : written / total;
            notifyListeners();
          },
        );
      }
      if (_disposed) {
        return;
      }
      appUpdatePhase = WorkerAppUpdatePhase.installing;
      appUpdateBytesDone = release.sizeBytes;
      appUpdateBytesTotal = release.sizeBytes;
      appUpdateProgress = 1;
      notifyListeners();
      final prompt = await _platform.installDownloadedApk(file.path);
      if (_disposed) {
        return;
      }
      if (prompt == WorkerAppInstallPrompt.permissionRequired) {
        _awaitingInstallPermission = true;
        appUpdatePhase = WorkerAppUpdatePhase.available;
        appUpdateProgress = 1;
        appUpdateError = workerAppUpdateUserMessage(
          const WorkerAppUpdateException('INSTALL_PERMISSION_REQUIRED'),
        );
      } else if (prompt == WorkerAppInstallPrompt.replaceRequired) {
        _awaitingInstallPermission = false;
        appUpdatePhase = WorkerAppUpdatePhase.available;
        appUpdateProgress = 1;
        appUpdateError = null;
        appUpdateNotice =
            'Confirm uninstall, then tap Install. This phone cannot replace the current app until that copy is removed.';
      } else {
        _awaitingInstallPermission = false;
        appUpdatePhase = WorkerAppUpdatePhase.available;
        appUpdateProgress = 1;
        appUpdateError = null;
        appUpdateNotice = 'Confirm the install screen to finish the update.';
      }
    } on WorkerAppUpdateException catch (error) {
      appUpdatePhase = WorkerAppUpdatePhase.failed;
      appUpdateError = workerAppUpdateUserMessage(error);
    } on PlatformException catch (error) {
      appUpdatePhase = WorkerAppUpdatePhase.failed;
      appUpdateError = error.message ?? 'Could not open the installer.';
    } catch (error, stackTrace) {
      _logError('App update failed', error, stackTrace);
      appUpdatePhase = WorkerAppUpdatePhase.failed;
      appUpdateError = 'Could not install the update.';
    } finally {
      _appUpdateInFlight = false;
      if (!_disposed) {
        notifyListeners();
      }
    }
  }

  Future<void> installOfferedModelUpdate() async {
    if (_disposed ||
        _appUpdateInFlight ||
        isGemmaDownloading ||
        isDeviceOffline) {
      return;
    }
    final release = _offeredModelRelease;
    if (release == null) {
      if (modelUpdateLabel != null) {
        modelUpdatePhase = WorkerAppUpdatePhase.failed;
        modelUpdateError =
            'Update details are unavailable. Refresh and try again.';
        notifyListeners();
      }
      return;
    }
    if (!release.canInstallOnThisApp) {
      modelUpdateNeedsNewerApp = true;
      modelUpdatePhase = WorkerAppUpdatePhase.failed;
      modelUpdateError = modelUpdateNeedsNewerAppMessage;
      notifyListeners();
      return;
    }

    await downloadGemmaModel(replaceInstalled: true);
    if (_disposed) {
      return;
    }
    if (isGemmaReady) {
      _installedModelSha256 = release.artifactSha256;
      await _writeInstalledModelSha(release.artifactSha256);
      _clearModelUpdateOffer();
      return;
    }
    modelUpdatePhase = WorkerAppUpdatePhase.failed;
    modelUpdateError = 'Could not install the update.';
    notifyListeners();
  }

  Future<String?> _readInstalledModelSha() async {
    final bytes = await _encryptedStore.read(installedModelShaStoreKey);
    if (bytes == null || bytes.isEmpty) {
      return null;
    }
    return utf8.decode(bytes);
  }

  Future<void> _writeInstalledModelSha(String sha256) {
    return _encryptedStore.write(
      installedModelShaStoreKey,
      Uint8List.fromList(utf8.encode(sha256)),
    );
  }

  void _clearModelUpdateOffer() {
    final hadCard = showsModelUpdateCard;
    _offeredModelRelease = null;
    modelUpdateLabel = null;
    modelUpdateNotes = null;
    modelUpdateError = null;
    modelUpdateNeedsNewerApp = false;
    modelUpdatePhase = WorkerAppUpdatePhase.idle;
    if (hadCard && !_disposed) {
      notifyListeners();
    }
  }

  void _rememberInstalledAppVersion(InstalledAppVersion? installed) {
    final name = installed?.versionName.trim();
    if (name == null || name.isEmpty || name == installedAppVersionName) {
      return;
    }
    installedAppVersionName = name;
  }

  Future<void> _deleteDownloadedAppUpdate() async {
    final root = await _platform.localStorePath();
    if (root == null || root.isEmpty) {
      return;
    }
    await deleteDownloadedWorkerAppUpdate(
      Directory('$root${Platform.pathSeparator}app-updates'),
    );
  }

  void _clearAppUpdateOffer() {
    final hadCard = showsAppUpdateCard;
    _offeredAppRelease = null;
    appUpdateVersionName = null;
    appUpdateNotes = null;
    appUpdateMandatory = false;
    appUpdateFromPlay = false;
    appUpdateProgress = 0;
    appUpdateBytesDone = 0;
    appUpdateBytesTotal = 0;
    appUpdateError = null;
    appUpdateNotice = null;
    _awaitingInstallPermission = false;
    appUpdatePhase = WorkerAppUpdatePhase.idle;
    if (hadCard && !_disposed) {
      notifyListeners();
    }
  }

  // ---------------------------------------------------------------------------
  // Availability
  // ---------------------------------------------------------------------------

  void setAvailable(bool value) {
    if (isDeviceOffline || available == value) {
      return;
    }

    available = value;

    if (value) {
      _logTask('Worker availability enabled - listening for assignments');

      unawaited(_platform.allowExecutionWhileLocked());
      unawaited(_platform.startAssignmentWatch());
      startAutoAssignmentLoop();
      _ensureLiveHeartbeat();
    } else {
      _logTask('Worker availability disabled - auto-assignment paused');

      stopAutoAssignmentLoop();
      _stopLiveHeartbeat();
      unawaited(_platform.stopAssignmentWatch());

      if (executionStatus.phase == ExecutionPhase.waitingForAssignment) {
        executionStatus = const ExecutionStatus(phase: ExecutionPhase.idle);
      }
    }

    notifyListeners();
  }

  // ---------------------------------------------------------------------------
  // Auto assignment
  // ---------------------------------------------------------------------------

  void startAutoAssignmentLoop() {
    if (_disposed || !available) {
      return;
    }
    if (!WorkerAssignmentLoopGate.mayStart(
      available: available,
      authenticated: _hasLiveWorkerSession,
    )) {
      _logTask(
        'Auto-assignment loop not started — worker auth is not valid',
        phase: WorkerPipelineLog.assign,
      );
      return;
    }

    _assignmentLoopWanted = true;
    _assignmentLoopGeneration++;
    final generation = _assignmentLoopGeneration;
    _assignmentLoopActive = true;
    unawaited(_runAutoAssignmentLoop(generation));
  }

  void stopAutoAssignmentLoop() {
    _assignmentLoopWanted = false;
    _assignmentLoopActive = false;
    _assignmentLoopGeneration++;
  }

  /// Heartbeats keep the phone "online" even after this loop has died.
  /// The next heartbeat starts it again. Reopening the app is not required.
  void _kickAssignmentLoopIfStalled() {
    if (_disposed || !available || isDeviceOffline) {
      return;
    }
    if (!WorkerAssignmentLoopGate.mayStart(
      available: available,
      authenticated: _hasLiveWorkerSession,
    )) {
      return;
    }
    if (_assignmentLoopActive) {
      final beat = _lastAssignmentLoopBeat;
      final since = _processingAssignmentSince;
      final attemptStuck =
          _processingAssignment &&
          !_isBusyExecuting &&
          since != null &&
          DateTime.now().difference(since) > _assignmentAttemptStall;
      final beatStale =
          beat != null &&
          DateTime.now().difference(beat) > _assignmentAttemptStall;
      if (!attemptStuck && !beatStale) {
        return;
      }
      _logTask(
        'Assignment loop stalled; polling again',
        phase: WorkerPipelineLog.assign,
      );
      _pollEpoch++;
      _processingAssignment = false;
      _processingAssignmentSince = null;
    }
    _lastAssignmentLoopBeat = DateTime.now();
    startAutoAssignmentLoop();
  }

  Future<void> _recheckAssignmentGate() async {
    if (isDeviceOffline) {
      return;
    }
    await _refreshBackendHealth();
    if (backendOnline && _connectivity.state != ConnectivityState.online) {
      _connectivity.restored();
    }
    if (_disposed || isGemmaReady || isGemmaDownloading || usesDevMockInference) {
      return;
    }
    try {
      await ensureModelReady().timeout(const Duration(seconds: 12));
    } on TimeoutException {
      _logTask(
        'Model readiness check timed out; assignment loop continues',
        phase: WorkerPipelineLog.assign,
      );
    } catch (error, stackTrace) {
      _logError(
        'Model readiness check failed; assignment loop continues',
        error,
        stackTrace,
        WorkerPipelineLog.assign,
      );
    }
  }

  Future<void> _runAutoAssignmentLoop(int generation) async {
    _logTask('Auto-assignment loop started', phase: WorkerPipelineLog.assign);
    try {
      await _coordinator.recoverInterruptedExecution();
    } catch (error, stackTrace) {
      _logError(
        'Interrupted execution recovery failed',
        error,
        stackTrace,
        WorkerPipelineLog.assign,
      );
    }

    while (!_disposed && generation == _assignmentLoopGeneration && available) {
      _lastAssignmentLoopBeat = DateTime.now();
      if (isDeviceOffline) {
        await Future<void>.delayed(assignmentPollInterval);
        continue;
      }
      if (!canAcceptAssignments) {
        await _recheckAssignmentGate();
        if (_disposed ||
            generation != _assignmentLoopGeneration ||
            !available) {
          break;
        }
        if (!canAcceptAssignments) {
          await Future<void>.delayed(assignmentPollInterval);
          continue;
        }
      }

      if (_processingAssignment || _isBusyExecuting) {
        final since = _processingAssignmentSince;
        final stuckBeforeRun =
            _processingAssignment &&
            !_isBusyExecuting &&
            since != null &&
            DateTime.now().difference(since) > _assignmentAttemptStall;
        if (stuckBeforeRun) {
          _logTask(
            'Assignment attempt stuck before execution; polling again',
            phase: WorkerPipelineLog.assign,
          );
          _pollEpoch++;
          _processingAssignment = false;
          _processingAssignmentSince = null;
        } else {
          await Future<void>.delayed(assignmentPollInterval);
          continue;
        }
      }

      if (_connectivity.state != ConnectivityState.online) {
        final delay = _connectivity.beginReconnect();
        _logTask(
          'Reconnect in ${delay.inSeconds}s '
          '(attempt ${_connectivity.attempt + 1})',
          phase: WorkerPipelineLog.assign,
        );
        notifyListeners();
        await Future<void>.delayed(delay);
        if (_disposed ||
            generation != _assignmentLoopGeneration ||
            !available) {
          break;
        }
      }

      try {
        await _processNextAssignment(
          announceEmptyQueue: false,
          waitSeconds: _assignmentLongPollSeconds,
        );
      } catch (error, stackTrace) {
        _logError(
          'Assignment poll failed; loop continues',
          error,
          stackTrace,
          WorkerPipelineLog.assign,
        );
      }

      if (_disposed || generation != _assignmentLoopGeneration || !available) {
        break;
      }

      if (_connectivity.state != ConnectivityState.online) {
        continue;
      }

      await Future<void>.delayed(assignmentPollInterval);
    }

    if (generation == _assignmentLoopGeneration) {
      _assignmentLoopActive = false;
      _logTask('Auto-assignment loop stopped', phase: WorkerPipelineLog.assign);
    }
  }

  // ---------------------------------------------------------------------------
  // Device readiness
  // ---------------------------------------------------------------------------

  Future<MemorySample> _readMemorySample() async {
    final snapshot = await _platform.readDeviceSnapshot();
    return MemorySample.measured(snapshot);
  }

  Future<void> _refreshDeviceReadiness() async {
    try {
      final snapshot = await _platform.readDeviceSnapshot();
      _applyDeviceNetwork(snapshot.network);

      _recordBatteryThreshold(
        previous: batteryPercent,
        next: snapshot.batteryPercent,
        charging: snapshot.isCharging,
      );
      batteryPercent = snapshot.batteryPercent;

      isCharging = snapshot.isCharging;

      isEmulator = snapshot.isEmulator;

      isX86Android = snapshot.isX86Android;

      _runtimeManager.configurePreferredBackend(
        WorkerModelCatalog.preferredInferenceBackend(
          isX86Android: isX86Android,
        ),
      );

      freeStorageMb = snapshot.freeStorageMb;

      thermalLabel = switch (snapshot.thermalState) {
        ThermalState.normal => 'Normal',
        ThermalState.warm => 'Warm',
        ThermalState.throttled => 'Throttled',
        ThermalState.critical => 'Critical',
      };
      DeviceInferencePlan.instance.readMemorySample = _readMemorySample;
      DeviceInferencePlan.instance.publishFromSnapshot(snapshot);

      if (isEmulator) {
        _logTask(
          'Emulator detected - battery treated as AC power for development',
        );
      }

      //
      // IMPORTANT CHANGE:
      //
      // x86 is no longer automatically mapped to Dev Mock.
      //
      // Gemma 4 `.litertlm` requires arm64-v8a; x86 emulators need
      // WORKER_USE_DEV_MOCK=true or a physical ARM device.
      //
      if (_devMockRequested) {
        _enableDevMockInference();

        _ocrEngineRef.delegate = _wrapOcrEngine(FakeOcrEngine());

        ocrModelsReady = true;

        _logTask(
          'WORKER_USE_DEV_MOCK=true - '
          'mock LLM and mock OCR enabled',
        );

        return;
      }

      if (isX86Android) {
        _logTask(
          'Android x86/x86_64 detected - '
          '${WorkerModelCatalog.displayName} uses CPU backend '
          '(OpenCL/GPU unavailable on x86 emulator)',
        );
      } else {
        _logTask(
          'Android ARM device detected - '
          'real ${WorkerModelCatalog.displayName} inference enabled',
        );
      }

      //
      // OCR: Gemma multimodal (default) or Paddle ONNX (WORKER_USE_PADDLE_OCR=true).
      //
      if (WorkerOcrBackendPolicy.usePaddleOcr) {
        _ocrEngineRef.delegate = _wrapOcrEngine(PaddleOcrEngine());
        ocrModelsReady = await PaddleOcrModelInstaller.verifyOnDevice(
          log: _logTask,
        );
        if (!ocrModelsReady) {
          _logTask('PaddleOCR models are not installed on device');
        }
      } else {
        _ocrEngineRef.delegate = _wrapOcrEngine(
          GemmaMultimodalOcrEngine(_qwenProcessor),
        );
        ocrModelsReady = isGemmaReady;
        _logTask(
          'OCR uses ${WorkerModelCatalog.displayName} multimodal '
          '(no separate Paddle bundle)',
        );
      }
    } catch (error, stackTrace) {
      _logError('Device readiness probe failed', error, stackTrace);
    }
  }

  String get batteryLabel {
    if (isEmulator) {
      return isCharging
          ? '$batteryPercent% (emulator AC)'
          : '$batteryPercent% (emulator)';
    }

    return isCharging ? '$batteryPercent% (charging)' : '$batteryPercent%';
  }

  String get storageLabel {
    if (freeStorageMb >= 1024) {
      return '${(freeStorageMb / 1024).toStringAsFixed(1)} GB free';
    }

    return '$freeStorageMb MB free';
  }

  // ---------------------------------------------------------------------------
  // Backend
  // ---------------------------------------------------------------------------

  Future<void> refreshBackendHealth() async {
    if (!isDeviceOffline) {
      await _resolveBackendUrl();
    }

    await _refreshBackendHealth();

    notifyListeners();
  }

  Future<void> _resolveBackendUrl() async {
    for (final candidate in WorkerConfig.connectionCandidates()) {
      try {
        final config = WorkerConfig(baseUrl: candidate);
        final health = await _http
            .get(config.resolve('/health/live'))
            .timeout(const Duration(seconds: 5));
        if (health.statusCode != 200) {
          continue;
        }

        final workerProbe = await _http
            .post(
              config.resolve(WorkerRoutes.createChallenge),
              headers: const {
                'Content-Type': 'application/json',
                'Idempotency-Key': 'worker-api-probe',
              },
              body: jsonEncode({'installationId': 'worker-api-probe'}),
            )
            .timeout(const Duration(seconds: 5));
        if (!WorkerConfig.workerApiProbeStatusAcceptable(
          workerProbe.statusCode,
        )) {
          _logTask(
            'Skipping $candidate — worker enrollment route missing '
            '(HTTP ${workerProbe.statusCode})',
          );
          continue;
        }

        if (_config.baseUrl != candidate) {
          _logTask(
            'Backend reachable at $candidate '
            '(was ${_config.baseUrl})',
          );
          _config.baseUrl = candidate;
          _api.reconfigure(_config);
        }
        return;
      } catch (_) {
        continue;
      }
    }

    _logTask(
      'No worker-gateway candidate responded - tried '
      '${WorkerConfig.connectionCandidates().join(", ")}',
    );
  }

  Future<void> _ensureWorkerSession() async {
    if (hasManualCredentials) {
      workerEnrolled = true;
      enrollmentMessage = null;
      _refreshHeartbeat();
      return;
    }
    if (_enrollmentPermanentlyBlocked) {
      return;
    }
    final nextAttempt = _nextEnrollmentAttemptAt;
    if (nextAttempt != null && DateTime.now().isBefore(nextAttempt)) {
      return;
    }

    try {
      _logTask('Enrollment started', phase: WorkerPipelineLog.enroll);
      final snapshot = await _platform.readDeviceSnapshot();
      final session = await _sessionLifecycle.ensureSession(
        snapshotOverride: snapshot,
      );
      _applyWorkerSession(session);
      _enrollmentAttempts = 0;
      _nextEnrollmentAttemptAt = null;
      _logTask(
        'Worker enrolled: ${session.workerId} device=${session.deviceId}',
        phase: WorkerPipelineLog.enroll,
      );
      _logTask(
        'Heartbeat ready (lastSeq=$_lastHeartbeatSequence)',
        phase: WorkerPipelineLog.heartbeat,
      );
    } on WorkerAuthRecoveryFailed catch (error) {
      workerEnrolled = false;
      _enrollmentPermanentlyBlocked = true;
      _nextEnrollmentAttemptAt = null;
      enrollmentMessage = error.message;
      _logError('Worker authentication recovery failed', error);
    } on WorkerApiException catch (error) {
      workerEnrolled = false;
      _enrollmentAttempts += 1;
      if (error.isNotFound) {
        _enrollmentPermanentlyBlocked = true;
        enrollmentMessage =
            'Enrollment endpoint unavailable: ${error.method} ${error.path}';
      } else {
        enrollmentMessage =
            'Enrollment failed (${error.method} ${error.path}: ${error.code})';
        if (_enrollmentAttempts >= _maxEnrollmentRetries) {
          _enrollmentPermanentlyBlocked = true;
        } else {
          _nextEnrollmentAttemptAt = DateTime.now().add(
            Duration(seconds: 15 * _enrollmentAttempts),
          );
        }
      }
      _logError('Worker enrollment failed', error);
    } catch (error, stackTrace) {
      workerEnrolled = false;
      _enrollmentAttempts += 1;
      enrollmentMessage = 'Enrollment failed';
      if (_enrollmentAttempts >= _maxEnrollmentRetries) {
        _enrollmentPermanentlyBlocked = true;
      } else {
        _nextEnrollmentAttemptAt = DateTime.now().add(
          Duration(seconds: 15 * _enrollmentAttempts),
        );
      }
      _logError('Worker enrollment failed', error, stackTrace);
    }

    _armEnrollmentRetry();
    notifyListeners();
  }

  void _armEnrollmentRetry() {
    _enrollmentRetryTimer?.cancel();
    _enrollmentRetryTimer = null;
    final nextAttempt = _nextEnrollmentAttemptAt;
    if (nextAttempt == null ||
        _enrollmentPermanentlyBlocked ||
        workerEnrolled ||
        _disposed) {
      return;
    }
    final delay = nextAttempt.difference(DateTime.now());
    _enrollmentRetryTimer = Timer(delay.isNegative ? Duration.zero : delay, () {
      unawaited(_retryEnrollmentAfterBackoff());
    });
  }

  Future<void> _retryEnrollmentAfterBackoff() async {
    if (_disposed || _enrollmentPermanentlyBlocked || workerEnrolled) {
      return;
    }
    await _ensureWorkerSession();
    if (_disposed) {
      return;
    }
    if (WorkerAssignmentLoopGate.mayStart(
      available: available,
      authenticated: hasManualCredentials || workerEnrolled,
    )) {
      startAutoAssignmentLoop();
    }
  }

  Future<void> _refreshSessionIfNeeded() async {
    if (hasManualCredentials) {
      return;
    }
    final expiresAt = _runtimeTokenExpiresAt;
    if (expiresAt == null ||
        !expiresAt.isBefore(
          DateTime.now().toUtc().add(const Duration(hours: 1)),
        )) {
      return;
    }
    try {
      final session = await _sessionLifecycle.ensureSession();
      _applyWorkerSession(session);
    } catch (error, stackTrace) {
      _logError('Worker session refresh failed', error, stackTrace);
    }
  }

  Future<void> _refreshBackendHealth() async {
    if (isDeviceOffline) {
      backendMessage = 'Phone has no internet connection.';
      lastSync = _formatNow();
      return;
    }
    try {
      final response = await _http
          .get(_config.resolve('/health/live'))
          .timeout(_config.requestTimeout);

      backendOnline = response.statusCode == 200;

      backendMessage = backendOnline
          ? 'Connected '
                '(${_config.baseUrl.host}:${_config.baseUrl.port})'
          : 'Unreachable '
                '(${_config.baseUrl.host}:${_config.baseUrl.port}). '
                'Open port 8081 in Windows Firewall and ensure '
                'the phone/emulator can reach the worker gateway.';
    } catch (error) {
      backendOnline = false;

      final hint = _config.baseUrl.host == '127.0.0.1'
          ? 'Run on PC: powershell -File tools/start_worker_dev.ps1'
          : 'Run tools/open_worker_gateway_firewall.ps1 '
                'as Administrator on the PC.';

      backendMessage =
          'Unreachable '
          '(${_config.baseUrl.host}:${_config.baseUrl.port}): '
          '$error. $hint';
    }

    lastSync = _formatNow();
  }

  Future<void> _sendHeartbeatIfConfigured() async {
    if (_disposed || _heartbeatSendInFlight || !available || isDeviceOffline) {
      return;
    }
    final heartbeat = _heartbeat;
    if (heartbeat == null) {
      return;
    }
    _heartbeatSendInFlight = true;

    try {
      final snapshot = await _platform.readDeviceSnapshot();
      final installedApp = await _platform.readInstalledAppVersion();
      final cpuUsageBps = _cpuUsageSampler.sample(
        totalJiffies: snapshot.cpuTotalJiffies,
        idleJiffies: snapshot.cpuIdleJiffies,
      );
      final installedModels = isGemmaReady
          ? [
              {
                'modelVersionId': WorkerModelCatalog.modelVersionId,
                'artifactSha256':
                    WorkerModelCatalog.pinnedDigestSha256.isNotEmpty
                    ? WorkerModelCatalog.pinnedDigestSha256
                    : WorkerModelCatalog.installedDigestMarker,
              },
            ]
          : const <Map<String, String>>[];
      final loadedModelIds = isGemmaReady
          ? [WorkerModelCatalog.modelVersionId]
          : const <String>[];

      final sequence = await heartbeat.send(
        context: _coordinator.heartbeatTelemetryContext(
          snapshot: snapshot,
          sequence: heartbeat.sequence,
          runtimeExclusiveGroups: _exclusiveGroups,
          installedModels: installedModels,
          loadedModelIds: loadedModelIds,
          cpuUsageBps: cpuUsageBps,
          identityLifecycleView: IdentityLifecycleTracer.instance.heartbeatView(
            runtimeGeneration: _processLifecycle.runtimeGeneration,
            nativeHandlesInvalidated:
                _processLifecycle.nativeHandlesInvalidated,
            hasActiveAssignment: _coordinator.activeAssignmentIds().isNotEmpty,
          ),
          appVersion: installedApp?.versionName,
          appVersionCode: installedApp?.versionCode,
        ),
      );
      await _persistHeartbeatSequence(sequence);
      if (_consecutiveHeartbeatFailures > 0) {
        WorkerPipelineLog.success(
          WorkerPipelineLog.heartbeat,
          'heartbeat.recovered',
          'Heartbeat recovered',
          attributes: {'attempt': _consecutiveHeartbeatFailures},
        );
        _consecutiveHeartbeatFailures = 0;
      }
    } catch (error, stackTrace) {
      _consecutiveHeartbeatFailures++;
      _logTask('Heartbeat failed: $error', phase: WorkerPipelineLog.heartbeat);
      // A 5 s heartbeat would flood the queue; record the first failure and
      // then every 12th consecutive one (about once a minute).
      if (_consecutiveHeartbeatFailures % 12 == 1) {
        WorkerPipelineLog.failure(
          WorkerPipelineLog.heartbeat,
          'heartbeat.failed',
          'Heartbeat failed',
          error: error,
          stackTrace: stackTrace,
          errorCode: error is WorkerApiException ? error.code : null,
          attributes: {
            'attempt': _consecutiveHeartbeatFailures,
            'httpStatus': error is WorkerApiException ? error.statusCode : null,
          },
        );
      }
    } finally {
      _heartbeatSendInFlight = false;
    }
  }

  int _consecutiveHeartbeatFailures = 0;

  // ---------------------------------------------------------------------------
  // Model readiness
  // ---------------------------------------------------------------------------

  Future<bool> ensureModelReady() {
    if (_modelReadyFuture != null) {
      return _modelReadyFuture!;
    }

    _modelReadyFuture = _ensureModelReadyInternal();

    return _modelReadyFuture!;
  }

  Future<bool> _installBundledAssetIfConfigured() async {
    final bundledAsset = WorkerModelCatalog.bundledAssetFromEnvironment();
    if (bundledAsset == null || usesDevMockInference) {
      return false;
    }

    if (await WorkerModelInstaller.verifyActive(log: _logTask)) {
      _setModelReady();
      return true;
    }

    if (modelPhase == ModelInstallPhase.downloading) {
      return false;
    }

    try {
      await GemmaBootstrap.ensureInitialized();

      _logTask(
        'Installing bundled model asset: '
        '$bundledAsset',
        phase: WorkerPipelineLog.model,
      );

      modelPhase = ModelInstallPhase.downloading;
      modelProgress = 0;
      notifyListeners();

      await WorkerModelInstaller.installBundledAsset(log: _logTask);

      if (await WorkerModelInstaller.ensureReady(log: _logTask)) {
        _setModelReady();
        _logTask(
          '${WorkerModelCatalog.displayName} '
          'installed from bundled asset',
          phase: WorkerPipelineLog.model,
        );
        return true;
      }
    } catch (error, stackTrace) {
      _logTask('Bundled model install failed: $error', phase: WorkerPipelineLog.model);
      WorkerModelEvents.recordFailureOnce(
        'Bundled model install failed',
        error,
        stackTrace: stackTrace,
      );
      modelPhase = ModelInstallPhase.failed;
      modelError = '$error';
    }

    notifyListeners();
    return false;
  }

  Future<bool> _ensureModelReadyInternal() async {
    return IdentityLifecycleTracer.instance.guardBootstrap(
      caller: 'WorkerAppController.ensureModelReady',
      body: () async {
        try {
          if (usesDevMockInference) {
            _setModelReady();
            return true;
          }

          if (await WorkerModelInstaller.verifyActive(log: _logTask)) {
            _setModelReady();
            return true;
          }

          final ready = await WorkerModelInstaller.ensureReady(log: _logTask);

          if (ready) {
            _setModelReady();
            return true;
          }

          if (await _installBundledAssetIfConfigured()) {
            return true;
          }
        } catch (error, stackTrace) {
          _logTask('Model check failed: $error', phase: WorkerPipelineLog.model);
          WorkerModelEvents.recordFailureOnce(
            'Model readiness check failed',
            error,
            stackTrace: stackTrace,
          );
        } finally {
          _modelReadyFuture = null;
        }

        return false;
      },
    );
  }
  // ---------------------------------------------------------------------------
  // Model cleanup
  // ---------------------------------------------------------------------------

  Future<void> _clearBrokenModelInstall() async {
    await _clearStaleDownloadTasks();

    _logTask(
      'Skipping active inference identity clear; '
      'preserving model registration',
    );
  }

  // ---------------------------------------------------------------------------
  // Dev mock
  // ---------------------------------------------------------------------------

  void _enableDevMockInference() {
    if (usesDevMockInference && _devMockAdapter != null) {
      _setModelReady();

      return;
    }

    usesDevMockInference = true;

    _devMockAdapter = DevMockInferenceAdapter();

    _inference.use(_devMockAdapter!);

    _setModelReady();

    _logTask(
      'Dev mock inference enabled - '
      'real on-device LLM inference is disabled',
    );
  }

  // ---------------------------------------------------------------------------
  // Model state
  // ---------------------------------------------------------------------------

  void _setModelReady() {
    IdentityLifecycleTracer.instance.recordMutation(
      kind: 'setModelReady',
      caller: 'WorkerAppController._setModelReady',
      afterState: {'modelPhase': ModelInstallPhase.ready.name},
    );
    if (modelPhase != ModelInstallPhase.ready) {
      WorkerPipelineLog.success(
        WorkerPipelineLog.model,
        ModelEventCodes.ready,
        usesDevMockInference
            ? 'Dev mock inference ready'
            : '${WorkerModelCatalog.displayName} ready for inference',
        attributes: {
          'modelId': WorkerModelCatalog.fileName,
          'fromState': modelPhase.name,
          'runtime': usesDevMockInference ? 'dev_mock' : 'litert',
        },
      );
    }
    modelPhase = ModelInstallPhase.ready;

    modelProgress = 1;

    modelError = null;

    if (executionStatus.phase == ExecutionPhase.preparing &&
        (executionStatus.detail?.contains('Install') ?? false)) {
      executionStatus = const ExecutionStatus(phase: ExecutionPhase.idle);
    }

    unawaited(_recordModelReadyMemory());
  }

  Future<void> _recordModelReadyMemory() async {
    try {
      final snap = await _platform.readDeviceSnapshot();
      WorkerProcessMemoryTelemetry.recordPhase(
        'model_ready',
        snap.toProcessMemorySnapshot(),
      );
    } catch (_) {
      // Telemetry must not affect model readiness.
    }
  }

  Future<void> _refreshModelState() async {
    await ensureModelReady();
  }

  Future<bool> _verifyAndMarkModelReady() async {
    try {
      if (await WorkerModelInstaller.verifyActive(log: _logTask)) {
        _setModelReady();

        return true;
      }

      if (await WorkerModelInstaller.ensureReady(log: _logTask)) {
        _setModelReady();

        return true;
      }
    } catch (error, stackTrace) {
      _logTask(
        'Model activation verification failed: $error',
        phase: WorkerPipelineLog.model,
      );
      WorkerModelEvents.recordFailureOnce(
        'Model activation verification failed',
        error,
        stackTrace: stackTrace,
      );
    }

    return false;
  }

  // ---------------------------------------------------------------------------
  // Model download
  // ---------------------------------------------------------------------------

  Future<void> downloadGemmaModel({
    bool replaceInstalled = false,
    bool triggeredByTask = false,
  }) async {
    if (isDeviceOffline) {
      return;
    }

    // Architecture §53: a task does not trigger a model fetch on the
    // package path; it starts from startup, the dialog or the model cards.
    if (triggeredByTask && ModelPackageConfig.enabledFromEnvironment) {
      _logTask('Model package install is not started by a task');
      return;
    }

    if (usesDevMockInference) {
      _logTask(
        'Dev mock inference is active - '
        'no real model download required',
      );

      _setModelReady();

      notifyListeners();

      return;
    }

    if (modelPhase == ModelInstallPhase.downloading) {
      return;
    }

    if (!replaceInstalled && await _verifyAndMarkModelReady()) {
      _logTask(
        '${WorkerModelCatalog.displayName} '
        'already active - skipping download',
      );

      lastSync = _formatNow();

      notifyListeners();

      return;
    }

    final resumeFromPause = modelPhase == ModelInstallPhase.paused;
    modelPhase = ModelInstallPhase.downloading;

    if (!resumeFromPause) {
      modelProgress = 0;
    }

    modelError = null;
    _modelDownloadPauseRequested = false;

    notifyListeners();

    try {
      // Disabled → null and the single-file path below runs unchanged.
      // Enabled but misconfigured → a configuration error, never a fallback.
      final package = ModelPackageConfig.fromEnvironment();
      await GemmaBootstrap.ensureInitialized();
      if (package != null) {
        await _installFromPackage(package);
        if (!await _verifyAndMarkModelReady()) {
          throw const ModelPackageException(
            ModelPackageFailureKind.activation,
            'NOT_READY_AFTER_INSTALL',
            'The installed model could not be activated',
          );
        }
        modelPackageStage = null;
        lastSync = _formatNow();
        notifyListeners();
        if (available && isGemmaReady) {
          startAutoAssignmentLoop();
        }
        return;
      }

      final snapshot = await _platform.readDeviceSnapshot();
      _storagePressure.ensureHeadroomForWork(snapshot);

      final bundledAsset = WorkerModelCatalog.bundledAssetFromEnvironment();

      var downloadUrl = WorkerModelCatalog.huggingFaceDownloadUrl;
      if (bundledAsset == null) {
        downloadUrl = await _resolveModelDownloadUrl();
      } else {
        _logTask('Model download URL: (bundled asset)');
      }

      _logTask(
        'Preparing ${WorkerModelCatalog.displayName} '
        '(${WorkerModelCatalog.approximateDownloadSize})',
      );

      if (bundledAsset != null) {
        _logTask(
          'Installing model from bundled asset: '
          '$bundledAsset',
        );

        await WorkerModelInstaller.installBundledAsset(log: _logTask);
      } else {
        await _installFromNetworkWithFallback(downloadUrl);
      }

      _logTask(
        'Model transfer completed - '
        'verifying inference activation',
      );

      if (!await _verifyAndMarkModelReady()) {
        throw StateError(
          'Download finished but '
          '${WorkerModelCatalog.displayName} '
          'could not be activated.',
        );
      }

      _logTask(
        '${WorkerModelCatalog.displayName} '
        'install verified - ready for inference',
      );
    } catch (error, stackTrace) {
      if (error is ModelDownloadPausedException) {
        modelPhase = ModelInstallPhase.paused;
        modelError = null;
        _logTask(
          'Model download paused at '
          '${(modelProgress * 100).toStringAsFixed(0)}%',
        );
      } else {
        WorkerModelEvents.recordFailureOnce(
          'Model setup failed',
          error,
          stackTrace: stackTrace,
          attributes: {
            'percent': (modelProgress * 100).round(),
            'modelId': WorkerModelCatalog.fileName,
          },
        );

        modelPhase = ModelInstallPhase.failed;

        modelError = error is ModelPackageException ? error.message : '$error';
        modelPackageStage = null;

        _logTask('Model setup failed: $error');
      }
    }

    lastSync = _formatNow();

    notifyListeners();

    if (available && isGemmaReady) {
      startAutoAssignmentLoop();
    }
  }

  Future<String> _resolveModelDownloadUrl() async {
    final source = _config.modelDownloadSource;
    final token = _accessTokenProvider.current;
    final usesGateway = WorkerModelDownloadPolicy.usesWorkerGatewayArtifact(
      source,
    );

    if (usesGateway && !backendOnline) {
      _logTask(
        'Backend offline — using direct Hugging Face URL: '
        '${WorkerModelCatalog.huggingFaceDownloadUrl}',
      );
      return WorkerModelCatalog.huggingFaceDownloadUrl;
    }

    try {
      final resolved = await WorkerModelDownloadResolver.resolveForDownload(
        config: _config,
        source: source,
        api: _api,
        accessToken: token,
      );
      _logTask(switch (source) {
        WorkerModelDownloadSource.server =>
          'Model download URL from server delivery: $resolved',
        WorkerModelDownloadSource.backendProxy =>
          'Using backend model proxy: $resolved',
        WorkerModelDownloadSource.direct => 'Model download URL: $resolved',
      });
      return resolved;
    } catch (error, stackTrace) {
      if (source == WorkerModelDownloadSource.direct) {
        rethrow;
      }
      _logError('Server model delivery unavailable', error, stackTrace);
      _logTask(
        'Falling back to Hugging Face: '
        '${WorkerModelCatalog.huggingFaceDownloadUrl}',
      );
      return WorkerModelCatalog.huggingFaceDownloadUrl;
    }
  }

  Future<void> _installFromPackage(ModelPackageSettings settings) async {
    _logTask('Installing ${WorkerModelCatalog.displayName} from the signed model package');
    var sampleBytes = modelBytesDone;
    var sampleAt = DateTime.now();
    await WorkerModelInstaller.installFromPackage(
      settings: settings,
      isRuntimeResident: () =>
          _runtimeManager.residencyState != ModelResidencyState.unloaded,
      log: _logTask,
      shouldAbort: () => _modelDownloadPauseRequested,
      onProgress: (progress) {
        modelPackageStage = progress.stage;
        modelBytesDone = progress.downloadedBytes;
        modelBytesTotal = progress.totalBytes;
        modelProgress = progress.totalBytes > 0
            ? (progress.downloadedBytes / progress.totalBytes).clamp(0.0, 1.0)
            : 0;
        final now = DateTime.now();
        final elapsed = now.difference(sampleAt).inMilliseconds;
        if (progress.stage != ModelPackageStage.downloading) {
          modelBytesPerSecond = null;
        } else if (elapsed >= 2000) {
          final rate = (progress.downloadedBytes - sampleBytes) * 1000 / elapsed;
          if (rate >= 0) {
            final previous = modelBytesPerSecond;
            modelBytesPerSecond = previous == null ? rate : previous * 0.7 + rate * 0.3;
          }
          sampleBytes = progress.downloadedBytes;
          sampleAt = now;
        }
        notifyListeners();
      },
    );
  }

  Future<void> _installFromNetworkWithFallback(String primaryUrl) async {
    try {
      await _installFromNetwork(primaryUrl);
    } catch (primaryError) {
      if (primaryError is ModelDownloadPausedException) {
        rethrow;
      }
      final fallbackUrl = WorkerModelCatalog.huggingFaceDownloadUrl;

      if (primaryUrl == fallbackUrl) {
        rethrow;
      }

      _logTask(
        'Primary model download failed '
        '($primaryError) - '
        'retrying via Hugging Face',
      );

      // Do not uninstall an already downloaded model.
      await _installFromNetwork(fallbackUrl);
    }
  }

  Future<void> _installFromNetwork(String downloadUrl) async {
    _logTask(
      'Starting network install: '
      '$downloadUrl',
    );

    final signingMaterial = await _platform.signingMaterial();
    await WorkerModelInstaller.installFromNetwork(
      downloadUrl: downloadUrl,
      signingKey: signingMaterial,
      log: _logTask,
      onProgress: (progress) {
        modelProgress = progress / 100.0;

        if (progress == 0 || progress >= 100 || progress % 10 == 0) {
          _logTask(
            'Model download progress: '
            '${progress.toStringAsFixed(0)}%',
          );
        }

        notifyListeners();
      },
      shouldAbortDownload: () => _modelDownloadPauseRequested,
    );
  }

  Future<void> _clearStaleDownloadTasks({bool forceReinstall = false}) async {
    if (forceReinstall) {
      final possibleModels = <String>{
        WorkerModelCatalog.fileName,
        'Qwen2.5-0.5B-Instruct_multi-prefill-seq_q8_ekv1280.task',
        'Qwen3-0.6B.litertlm',
        'gemma-4-E4B-it.litertlm',
      };

      for (final modelId in possibleModels) {
        try {
          await FlutterGemma.uninstallModel(modelId);
        } catch (_) {
          // Ignore missing model.
        }
      }
    }

    try {
      await FileDownloader().reset(group: 'smart_downloads');

      if (forceReinstall) {
        _logTask(
          'Cleared partial model downloads '
          'before retry',
        );
      }
    } catch (error) {
      _logTask(
        'Could not reset download tasks: '
        '$error',
      );
    }
  }

  // ---------------------------------------------------------------------------
  // Model UI
  // ---------------------------------------------------------------------------

  String get modelDownloadUrl {
    if (usesDevMockInference) {
      return '';
    }

    if (WorkerModelCatalog.bundledAssetFromEnvironment() != null) {
      return '';
    }

    return WorkerModelDownloadResolver.resolveStatic(
      config: _config,
      source: _config.modelDownloadSource,
    );
  }

  /// User-facing download control on Home (no product name on the button).
  String get modelDownloadButtonLabel => switch (modelPhase) {
    ModelInstallPhase.downloading => 'Downloading…',
    ModelInstallPhase.paused => 'Resume download',
    _ => 'Update',
  };

  // ---------------------------------------------------------------------------
  // Task requirements
  // ---------------------------------------------------------------------------

  Future<bool> _assignmentNeedsLlm(WorkerAssignment assignment) async {
    final v1 = TaskTypeMapper.toV1(assignment.taskType);

    if (v1 == null) {
      return true;
    }

    return TaskTypeMapper.requiresLlm(v1);
  }

  Future<bool> _assignmentNeedsOcr(WorkerAssignment assignment) async {
    final v1 = TaskTypeMapper.toV1(assignment.taskType);

    if (v1 == null) {
      return false;
    }

    return TaskTypeMapper.requiresOcr(v1);
  }

  // ---------------------------------------------------------------------------
  // Assignment execution
  // ---------------------------------------------------------------------------

  Future<void> pollAndRunTask() => _processNextAssignment();

  Future<void> _processNextAssignment({
    bool announceEmptyQueue = true,
    int waitSeconds = 0,
  }) async {
    if (_processingAssignment) {
      return;
    }

    final epoch = _pollEpoch;
    _processingAssignment = true;
    _processingAssignmentSince = DateTime.now();

    try {
      await _runAssignmentCycle(
        announceEmptyQueue: announceEmptyQueue,
        waitSeconds: waitSeconds,
        epoch: epoch,
      );
    } catch (error, stackTrace) {
      _logTask(
        'Assignment poll failed; loop continues: $error',
        phase: WorkerPipelineLog.assign,
      );
      final blocked = error is ConstraintBlockedException;
      WorkerPipelineLog.event(
        WorkerPipelineLog.assign,
        blocked ? 'assignment.poll.blocked' : 'assignment.poll.failed',
        blocked
            ? 'Assignment poll skipped by a device constraint; loop continues'
            : 'Assignment poll failed; loop continues',
        level: blocked ? WorkerEventLevel.warn : WorkerEventLevel.error,
        outcome: WorkerEventOutcome.failure,
        error: error,
        stackTrace: blocked ? null : stackTrace,
        errorCode: blocked
            ? 'CONSTRAINT_${error.violation.name.toUpperCase()}'
            : null,
        attributes: {'batteryPercent': _batteryPercentForEvents},
      );
    } finally {
      if (epoch == _pollEpoch) {
        _processingAssignment = false;
        _processingAssignmentSince = null;
      }
    }
  }

  Future<void> _runAssignmentCycle({
    required bool announceEmptyQueue,
    required int waitSeconds,
    required int epoch,
  }) async {
    _logTask('Checking for next assignment', phase: WorkerPipelineLog.assign);

    _logTask(
      'Worker base URL: '
      '${_config.baseUrl}',
    );

    _logTask(
      'Pre-checks: '
      'available=$available, '
      'modelPhase=$modelPhase, '
      'modelReady=$isGemmaReady, '
      'mock=$usesDevMockInference',
    );

    try {
      await _refreshBackendHealth();

      await _refreshDeviceReadiness().timeout(const Duration(seconds: 12));

      _logTask(
        'Device: '
        'battery=$batteryLabel '
        'emulator=$isEmulator '
        'x86=$isX86Android',
      );

      _logTask(
        'Backend health: '
        'online=$backendOnline '
        'message="$backendMessage"',
      );

      if (!backendOnline) {
        if (_connectivity.state == ConnectivityState.reconnecting) {
          _connectivity.stillOffline();
        } else {
          _connectivity.lost();
        }
        _logTask(
          'Assignment aborted - '
          'backend offline',
        );

        return;
      }

      if (_connectivity.state != ConnectivityState.online) {
        _connectivity.restored();
      }

      if (!_hasLiveWorkerSession) {
        await _ensureWorkerSession().timeout(const Duration(seconds: 12));
        if (!_hasLiveWorkerSession) {
          _logTask(
            'Assignment aborted - '
            'worker not enrolled (${enrollmentMessage ?? "unknown"})',
          );
          return;
        }
      }

      await _refreshSessionIfNeeded().timeout(const Duration(seconds: 12));

      await _sendHeartbeatIfConfigured().timeout(const Duration(seconds: 12));

      if (epoch != _pollEpoch) {
        return;
      }

      if (await _coordinator.hasPendingServerSync().timeout(
        const Duration(seconds: 12),
      )) {
        _logTask(
          'Pending server sync; reconcile before assignments:next',
          phase: WorkerPipelineLog.assign,
        );
        final flushed = await _coordinator.flushPendingServerSync();
        final uploadsLeft = await _flushDeferredResultUploads();
        if (!flushed || uploadsLeft) {
          if (_connectivity.state == ConnectivityState.reconnecting) {
            _connectivity.stillOffline();
          } else {
            _connectivity.lost();
          }
          executionStatus = executionStatus.copyWith(
            serverSync: ServerSyncState.pending,
          );
          notifyListeners();
          return;
        }
        if (await _coordinator.hasPendingServerSync()) {
          _logTask(
            'Server sync still pending; assignments:next skipped',
            phase: WorkerPipelineLog.assign,
          );
          return;
        }
        if (executionStatus.serverSync != ServerSyncState.idle) {
          executionStatus = executionStatus.copyWith(
            serverSync: ServerSyncState.idle,
          );
          notifyListeners();
        }
      }

      if (!available) {
        _logTask(
          'Assignment aborted - '
          'worker availability is off',
        );

        return;
      }

      if (!isGemmaReady) {
        await ensureModelReady().timeout(const Duration(seconds: 12));
      }

      if (epoch != _pollEpoch) {
        return;
      }

      _logTask(
        'Model check: '
        'name=${WorkerModelCatalog.displayName}, '
        'phase=$modelPhase, '
        'ready=$isGemmaReady',
      );

      _logTask(
        'Polling assignments:next from worker-gateway',
        phase: WorkerPipelineLog.assign,
      );

      final assignment = await _coordinator.pollAssignment(
        waitSeconds: waitSeconds,
      );

      if (assignment == null) {
        _logTask('No tasks in queue');

        if (announceEmptyQueue) {
          executionStatus = const ExecutionStatus(
            phase: ExecutionPhase.idle,
            detail:
                'No tasks in queue. Create a task in the customer portal first.',
          );

          lastSync = _formatNow();
          notifyListeners();
        }

        return;
      }

      _logTask(
        '[ASSIGNMENT RECEIVED] '
        'assignmentId=${assignment.assignmentId} '
        'taskId=${assignment.taskId ?? "-"} '
        'taskType=${assignment.taskType}',
      );
      WorkerPipelineLog.event(
        WorkerPipelineLog.assign,
        'assignment.received',
        'Assignment received from worker-gateway',
        assignmentId: assignment.assignmentId,
        taskType: assignment.taskType,
        attributes: {'modelVersion': assignment.modelVersionId},
      );

      lastPortalTaskId = assignment.taskId ?? assignment.assignmentId;
      lastAssignmentId = assignment.assignmentId;
      executionStatus = ExecutionStatus(
        phase: ExecutionPhase.preparing,
        detail:
            'Portal task ${assignment.taskId ?? assignment.assignmentId} received',
        taskType: assignment.taskType,
        assignmentId: assignment.assignmentId,
        taskId: assignment.taskId,
      );
      notifyListeners();

      _logTask(
        'Task ${assignment.taskId ?? assignment.assignmentId} '
        '(${assignment.taskType})',
      );

      if (!isGemmaReady && await _assignmentNeedsLlm(assignment)) {
        _logTask(
          'LLM model not ready after poll - '
          'attempting bundled install before execution',
        );

        await _installBundledAssetIfConfigured();

        if (!isGemmaReady) {
          await downloadGemmaModel(triggeredByTask: true);
        }

        if (!isGemmaReady) {
          lastPortalTaskId = assignment.taskId;

          lastAssignmentId = assignment.assignmentId;

          executionStatus = ExecutionStatus(
            phase: ExecutionPhase.preparing,
            detail:
                'Task '
                '${assignment.taskId ?? assignment.assignmentId} '
                'received. Install '
                '${WorkerModelCatalog.displayName} '
                'to run ${assignment.taskType}.',
            taskType: assignment.taskType,
            assignmentId: assignment.assignmentId,
            taskId: assignment.taskId,
          );

          _logTask(
            'LLM model not ready - '
            'open Profile to finish '
            '${WorkerModelCatalog.displayName} setup',
          );
          WorkerPipelineLog.warn(
            WorkerPipelineLog.assign,
            'assignment.blocked.model_not_ready',
            'Assignment received but the model is not ready',
            errorCode: 'MODEL_NOT_READY',
            attributes: {'fromState': modelPhase.name, 'stage': assignment.taskType},
          );

          lastSync = _formatNow();

          notifyListeners();

          return;
        }
      }

      if (await _assignmentNeedsOcr(assignment) && !ocrModelsReady) {
        if (WorkerOcrBackendPolicy.usePaddleOcr) {
          ocrModelsReady = await PaddleOcrModelInstaller.verifyOnDevice(
            log: _logTask,
          );
          if (!ocrModelsReady && !usesDevMockInference) {
            _logTask(
              'OCR models not on device - '
              'sideload with '
              'tools/push_paddleocr_models_to_device.ps1',
            );
          }
        } else {
          ocrModelsReady = isGemmaReady;
        }
      }

      lastPortalTaskId = assignment.taskId;

      lastAssignmentId = assignment.assignmentId;

      _devMockAdapter?.setTaskTypeHint(assignment.taskType);

      final accepted = await _coordinator.acceptPolledAssignment(assignment);
      if (accepted == null) {
        _logTask('Duplicate assignment delivery ignored');
        return;
      }

      await _coordinator.executeAssignment(accepted);

      final uploadAccepted = await _uploadAssignmentOutput(assignment);

      if (uploadAccepted &&
          executionStatus.phase == ExecutionPhase.completed &&
          !_lastUploadIncludedFibonai) {
        await _creditCompletedAssignment(assignment.assignmentId);
      }

      _logTask(
        'Assignment finished: '
        'phase=${executionStatus.phase} '
        'detail=${executionStatus.detail ?? "(none)"}',
      );

      lastSync = _formatNow();
    } catch (error, stackTrace) {
      if (NetworkFailure.isTransport(error)) {
        executionStatus = executionStatus.copyWith(
          serverSync: ServerSyncState.pending,
        );
        _connectivity.lost();
        _logTask('Assignment sync deferred; execution state kept: $error');
        WorkerPipelineLog.warn(
          WorkerPipelineLog.assign,
          'assignment.sync.deferred',
          'Assignment sync deferred; execution state kept',
          error: error,
        );
        lastSync = _formatNow();
        notifyListeners();
        return;
      }
      _logTask('Assignment run failed: $error', phase: WorkerPipelineLog.assign);
      WorkerPipelineLog.failure(
        WorkerPipelineLog.assign,
        'assignment.run.failed',
        'Assignment run failed',
        error: error,
        stackTrace: stackTrace,
        errorCode: error is WorkerError ? error.code.name : null,
        assignmentId: executionStatus.assignmentId,
        taskType: executionStatus.taskType,
      );

      modelError = '$error';

      executionStatus = ExecutionStatus(
        phase: ExecutionPhase.failed,
        detail: '$error',
        taskType: executionStatus.taskType,
        assignmentId: executionStatus.assignmentId,
      );

      lastSync = _formatNow();
    }

    notifyListeners();
  }

  // ---------------------------------------------------------------------------
  // Local demo
  // ---------------------------------------------------------------------------

  Future<void> _runLocalDemoTask() async {
    _logTask(
      'Local demo task - '
      'preparing on-device inference',
    );

    executionStatus = const ExecutionStatus(
      phase: ExecutionPhase.preparing,
      taskType: 'text.generate',
    );

    notifyListeners();

    final input = 'Summarize EdgeMint worker readiness in one sentence.';

    _logTask(
      'Loading adapter for profile '
      '${WorkerModelCatalog.profileId}',
    );

    final adapter = GemmaLiteRtInferenceAdapter();

    final signingMaterial = await _platform.signingMaterial();

    await adapter.loadVerified(
      ModelArtifact(
        modelVersionId: WorkerModelCatalog.modelVersionId,
        digestSha256: WorkerModelCatalog.installedDigestMarker,
        signatureSha256: WorkerModelCatalog.installedAttestationSignature(
          signingMaterial,
        ),
        backend: InferenceBackend.liteRt,
        bytes: Uint8List.fromList([0]),
      ),
      signingKey: signingMaterial,
    );

    executionStatus = executionStatus.copyWith(
      phase: ExecutionPhase.running,
      progressMilli: 0,
    );

    _logTask(
      'Running inference '
      '(input length=${input.length})',
    );

    notifyListeners();

    final output = await adapter.run(
      inputBytes: Uint8List.fromList(utf8.encode(input)),
      resumedState: null,
      onProgress: (progress) async {
        if (progress == 0 || progress >= 500 || progress == 1000) {
          _logTask(
            'Inference progress: '
            '${(progress / 10).toStringAsFixed(0)}%',
          );
        }

        executionStatus = executionStatus.copyWith(progressMilli: progress);

        notifyListeners();
      },
    );

    await adapter.dispose();

    final resultPreview = utf8.decode(output.resultBytes);

    _logTask(
      'Local demo completed '
      '(${resultPreview.length} chars): '
      '${resultPreview.length > 120 ? "${resultPreview.substring(0, 120)}..." : resultPreview}',
    );

    executionStatus = ExecutionStatus(
      phase: ExecutionPhase.completed,
      progressMilli: 1000,
      detail: resultPreview,
      taskType: 'text.generate',
    );

    lastSync = _formatNow();

    notifyListeners();
  }

  // ---------------------------------------------------------------------------
  // Helpers
  // ---------------------------------------------------------------------------

  String _formatNow() =>
      '${DateTime.now().hour.toString().padLeft(2, '0')}:'
      '${DateTime.now().minute.toString().padLeft(2, '0')}';

  Uri _resolveDevServiceUrl(String url) {
    return WorkerConfig.resolveDevServiceUrl(
      workerGatewayBaseUrl: _config.baseUrl,
      embeddedServiceUrl: url,
    );
  }

  Future<http.Response> _fetchAssignmentResource(
    Uri url, {
    Map<String, String>? headers,
    required Duration timeout,
  }) async {
    try {
      final response = await _http.get(url, headers: headers).timeout(timeout);
      if (response.statusCode != 200) {
        throw InputFetchException.unavailable(
          url,
          statusCode: response.statusCode,
        );
      }
      return response;
    } on InputFetchException {
      rethrow;
    } on TimeoutException {
      throw InputFetchException.timeout(url);
    } on http.ClientException {
      throw InputFetchException.unavailable(url);
    } on SocketException {
      throw InputFetchException.unavailable(url);
    }
  }

  // ---------------------------------------------------------------------------
  // Assignment input
  // ---------------------------------------------------------------------------

  Future<AssignmentInputBundle> _loadAssignmentInput(
    WorkerAssignment assignment,
  ) async {
    final manifestUrl = _resolveDevServiceUrl(
      assignment.inputManifestUrl,
    ).replace(queryParameters: {'taskType': assignment.taskType});

    _logTask(
      '[INPUT MANIFEST] '
      'assignmentId=${assignment.assignmentId} '
      'taskType=${assignment.taskType} '
      'url=$manifestUrl',
    );

    final headers = <String, String>{};
    final token = _accessTokenProvider.current;
    if (token.isNotEmpty) {
      headers['Authorization'] = 'Bearer $token';
    }

    final response = await _fetchAssignmentResource(
      manifestUrl,
      headers: headers,
      timeout: const Duration(seconds: 15),
    );

    final manifest = jsonDecode(response.body) as Map<String, dynamic>;

    final prompt =
        manifest['prompt'] as String? ??
        'Process ${assignment.taskType} task '
            '${assignment.taskId ?? assignment.assignmentId}';

    _logTask(
      '[TASK INPUT] '
      'assignmentId=${assignment.assignmentId} '
      'taskType=${assignment.taskType} '
      'promptChars=${prompt.length}',
    );

    if (kDebugMode || _verboseTaskLogs) {
      _logTask('[TASK PROMPT] ${_preview(prompt)}');
    }

    final inputText = manifest['inputText'] as String?;
    final contentText = manifest['contentText'] as String?;
    final instructions = manifest['instructions'] as String?;
    final options = manifest['options'] as Map<String, dynamic>?;
    final summarizeOptions = options?['summarize'];
    WorkerContentDiagnostics.logText(
      label: 'TASK MANIFEST PROMPT (preview only, not inference input)',
      content: prompt,
      metadata: {
        'taskId': assignment.taskId ?? assignment.assignmentId,
        'assignmentId': assignment.assignmentId,
        'taskType': assignment.taskType,
      },
    );
    WorkerContentDiagnostics.logText(
      label: 'TASK SOURCE inputText',
      content: inputText ?? contentText,
      metadata: {
        'taskId': assignment.taskId ?? assignment.assignmentId,
        'assignmentId': assignment.assignmentId,
      },
    );
    WorkerContentDiagnostics.logText(
      label: 'TASK INSTRUCTIONS',
      content: instructions,
      metadata: {
        'taskId': assignment.taskId ?? assignment.assignmentId,
        'assignmentId': assignment.assignmentId,
      },
    );
    if (summarizeOptions != null) {
      WorkerContentDiagnostics.logText(
        label: 'TASK OPTIONS summarize',
        content: jsonEncode(summarizeOptions),
        metadata: {
          'taskId': assignment.taskId ?? assignment.assignmentId,
          'assignmentId': assignment.assignmentId,
        },
      );
    }

    final contentUrl = manifest['inputContentUrl'] as String?;

    final Uint8List inputBytes;
    Uint8List? compareImageBytes;
    final bool isImageInput;

    if (contentUrl != null && contentUrl.isNotEmpty) {
      final resolvedContentUrl = _resolveDevServiceUrl(contentUrl);

      _logTask(
        '[TASK CONTENT] '
        'downloading=$resolvedContentUrl',
      );

      final mediaResponse = await _fetchAssignmentResource(
        resolvedContentUrl,
        timeout: const Duration(seconds: 30),
      );

      inputBytes = mediaResponse.bodyBytes;

      isImageInput = true;

      _logTask(
        '[TASK CONTENT] '
        'loadedBytes=${inputBytes.length}',
      );

      final compareContentUrl = manifest['compareInputContentUrl'] as String?;
      if (compareContentUrl != null && compareContentUrl.isNotEmpty) {
        final resolvedCompareUrl = _resolveDevServiceUrl(compareContentUrl);

        _logTask(
          '[TASK COMPARE CONTENT] '
          'downloading=$resolvedCompareUrl',
        );

        final compareResponse = await _fetchAssignmentResource(
          resolvedCompareUrl,
          timeout: const Duration(seconds: 30),
        );

        compareImageBytes = compareResponse.bodyBytes;

        _logTask(
          '[TASK COMPARE CONTENT] '
          'loadedBytes=${compareImageBytes.length}',
        );
      }
    } else {
      inputBytes = Uint8List.fromList(utf8.encode(prompt));

      isImageInput = false;

      _logTask(
        '[TASK TEXT] '
        'utf8Bytes=${inputBytes.length}',
      );
    }

    final signingMaterial = await _platform.signingMaterial();

    return AssignmentInputBundle(
      inputBytes: inputBytes,
      compareImageBytes: compareImageBytes,
      inputDigest: sha256Hex(inputBytes),
      manifest: manifest,
      isImageInput: isImageInput,
      modelArtifact: ModelArtifact(
        modelVersionId: WorkerModelCatalog.modelVersionId,
        digestSha256: WorkerModelCatalog.installedDigestMarker,
        signatureSha256: WorkerModelCatalog.installedAttestationSignature(
          signingMaterial,
        ),
        backend: InferenceBackend.liteRt,
        bytes: Uint8List.fromList([0]),
      ),
    );
  }

  // ---------------------------------------------------------------------------
  // Assignment output
  // ---------------------------------------------------------------------------

  Future<bool> _uploadAssignmentOutput(WorkerAssignment assignment) async {
    if (executionStatus.phase != ExecutionPhase.completed) {
      return false;
    }

    final assignmentId = assignment.assignmentId;
    if (_outputUploadCoordinator.statusFor(assignmentId) ==
        AssignmentOutputUploadStatus.accepted) {
      return true;
    }
    if (_outputUploadCoordinator.shouldSkipUpload(assignmentId)) {
      _logTask(
        'Output upload skipped (${_outputUploadCoordinator.statusFor(assignmentId).name}): '
        '$assignmentId',
      );
      return false;
    }
    if (!_outputUploadCoordinator.markInFlight(assignmentId)) {
      _logTask('Output upload skipped (concurrent): $assignmentId');
      return false;
    }

    final resultText = executionStatus.detail;

    if (resultText == null || resultText.isEmpty) {
      _outputUploadCoordinator.releaseInFlight(assignmentId);
      return false;
    }

    try {
      final uploadUrl = _resolveDevServiceUrl(assignment.outputUploadUrl);

      WorkerPipelineLog.event(
        WorkerPipelineLog.assign,
        'assignment.settlement.started',
        'Result upload started',
        assignmentId: assignment.assignmentId,
        taskType: assignment.taskType,
      );
      _logTask(
        'Uploading result to '
        '$uploadUrl',
      );

      final lastOutput = _inference.lastOutput;

      final pipelineResult = _taskEngine.lastResult;

      final metrics = <String, dynamic>{
        'taskType': assignment.taskType,
        'taskId': assignment.taskId,
        'assignmentId': assignment.assignmentId,
        if (_runtimeDeviceId != null && _runtimeDeviceId!.isNotEmpty)
          'deviceId': _runtimeDeviceId,
      };

      if (pipelineResult != null) {
        metrics['structuredResultJson'] = jsonEncode(pipelineResult.toJson());
        final transcript = pipelineResult.output?['modelTranscript'];
        if (transcript is String && transcript.trim().isNotEmpty) {
          metrics['modelTranscript'] = transcript.trim();
        }
      }

      final payload = <String, dynamic>{
        'resultText': resultText,
        'metrics': metrics,
      };

      if (lastOutput != null && lastOutput.metrics['outputKind'] == 'image') {
        payload['resultFileBase64'] = base64Encode(lastOutput.resultBytes);

        payload['resultFileName'] = 'result.png';

        payload['resultMimeType'] =
            lastOutput.metrics['outputMimeType'] ?? 'image/png';

        _logTask(
          'Including image result '
          '(${lastOutput.resultBytes.length} bytes)',
        );
      }

      _logTask(
        '[OUTPUT UPLOAD] '
        'taskId=${assignment.taskId ?? "-"} '
        'assignmentId=${assignment.assignmentId} '
        'chars=${resultText.length} '
        'result="${_preview(resultText)}"',
      );

      final encodedPayload = jsonEncode(payload);
      for (
        var attempt = 0;
        attempt < _outputUploadCoordinator.maxAttempts;
        attempt += 1
      ) {
        try {
          final response = await _http
              .post(
                uploadUrl,
                headers: const {'Content-Type': 'application/json'},
                body: encodedPayload,
              )
              .timeout(const Duration(seconds: 15));

          _logTask(
            '[OUTPUT RESPONSE] '
            'status=${response.statusCode} '
            'taskId=${assignment.taskId ?? "-"} '
            'attempt=${attempt + 1}',
          );

          if (kDebugMode || _verboseTaskLogs) {
            _logTask(
              '[OUTPUT RESPONSE BODY] '
              '${_preview(response.body)}',
            );
          }

          if (response.statusCode >= 200 && response.statusCode < 300) {
            _outputUploadCoordinator.markAccepted(assignmentId);
            WorkerPipelineLog.success(
              WorkerPipelineLog.assign,
              'assignment.settlement.completed',
              'Result upload accepted',
              assignmentId: assignment.assignmentId,
              taskType: assignment.taskType,
            );
            _applyServerFibonai(response.body);
            _logTask(
              'Portal task '
              '${assignment.taskId ?? "?"} '
              'marked completed',
            );
            return true;
          }

          if (_outputUploadCoordinator.isTerminalHttpStatus(
            response.statusCode,
          )) {
            _outputUploadCoordinator.markRejectedTerminal(assignmentId);
            executionStatus = executionStatus.copyWith(
              phase: ExecutionPhase.failed,
              detail:
                  'Portal rejected output: '
                  '${_preview(response.body, maxLength: 240)}',
            );
            notifyListeners();
            return false;
          }

          if (_outputUploadCoordinator.isRetryableHttpStatus(
                response.statusCode,
              ) &&
              attempt + 1 < _outputUploadCoordinator.maxAttempts) {
            _logTask(
              'Output upload retryable HTTP ${response.statusCode}; '
              'retry ${attempt + 2}/${_outputUploadCoordinator.maxAttempts}',
            );
            await Future<void>.delayed(
              _outputUploadCoordinator.backoffForAttempt(attempt),
            );
            continue;
          }

          _logTask('Output upload HTTP ${response.statusCode}');
          _outputUploadCoordinator.releaseInFlight(assignmentId);
          return false;
        } on TimeoutException catch (error, stackTrace) {
          if (attempt + 1 < _outputUploadCoordinator.maxAttempts) {
            _logTask(
              'Output upload timeout; '
              'retry ${attempt + 2}/${_outputUploadCoordinator.maxAttempts}',
            );
            await Future<void>.delayed(
              _outputUploadCoordinator.backoffForAttempt(attempt),
            );
            continue;
          }
          _logError('Output upload timed out', error, stackTrace);
          await _deferResultUpload(
            assignment,
            uploadUrl: uploadUrl,
            payload: payload,
            outcome: 'UNKNOWN_OUTCOME',
          );
          _outputUploadCoordinator.releaseInFlight(assignmentId);
          return false;
        }
      }

      _outputUploadCoordinator.releaseInFlight(assignmentId);
      return false;
    } catch (error, stackTrace) {
      WorkerPipelineLog.failure(
        WorkerPipelineLog.assign,
        'assignment.settlement.failed',
        'Result upload failed',
        error: error,
        stackTrace: stackTrace,
        assignmentId: assignment.assignmentId,
        taskType: assignment.taskType,
      );
      _logError('Output upload failed', error, stackTrace);
      if (NetworkFailure.isTransport(error)) {
        await _deferResultUpload(
          assignment,
          uploadUrl: _resolveDevServiceUrl(assignment.outputUploadUrl),
          payload: {
            'resultText': resultText,
            'metrics': {
              'taskType': assignment.taskType,
              'taskId': assignment.taskId,
              'assignmentId': assignment.assignmentId,
            },
          },
          outcome: 'UNKNOWN_OUTCOME',
        );
      }
      _outputUploadCoordinator.releaseInFlight(assignmentId);
      return false;
    }
  }

  Future<void> _deferResultUpload(
    WorkerAssignment assignment, {
    required Uri uploadUrl,
    required Map<String, dynamic> payload,
    required String outcome,
  }) async {
    await _coordinator.deferServerOperation(
      kind: 'resultUpload',
      idempotencyKey: 'result-upload-${assignment.attemptId}',
      assignment: assignment,
      body: {'uploadUrl': uploadUrl.toString(), 'payload': payload},
      outcome: outcome,
    );
    executionStatus = executionStatus.copyWith(
      serverSync: outcome == 'UNKNOWN_OUTCOME'
          ? ServerSyncState.unknownOutcome
          : ServerSyncState.pending,
    );
    _connectivity.lost();
    notifyListeners();
  }

  Future<bool> _flushDeferredResultUploads() async {
    final pending = await _coordinator.pendingResultUploads();
    var stillPending = false;
    for (final upload in pending) {
      try {
        final response = await _http
            .post(
              Uri.parse(upload.uploadUrl),
              headers: const {'Content-Type': 'application/json'},
              body: jsonEncode(upload.payload),
            )
            .timeout(const Duration(seconds: 15));
        if (response.statusCode >= 200 && response.statusCode < 300) {
          await _coordinator.ackServerSync(upload.idempotencyKey);
          continue;
        }
        if (response.statusCode == 409 || response.statusCode == 410) {
          await _coordinator.ackServerSync(upload.idempotencyKey);
          continue;
        }
        stillPending = true;
      } catch (error) {
        stillPending = true;
        if (NetworkFailure.isTransport(error)) {
          break;
        }
      }
    }
    return stillPending;
  }

  // ---------------------------------------------------------------------------
  // Execution status
  // ---------------------------------------------------------------------------

  void _onExecutionStatus(ExecutionStatus status) {
    executionStatus = status;

    _logTask(
      'Execution status: '
      'phase=${status.phase} '
      'task=${status.taskType ?? "-"} '
      'progress=${status.progressMilli}',
    );

    notifyListeners();
  }

  // ---------------------------------------------------------------------------
  // Lifecycle
  // ---------------------------------------------------------------------------

  void handleAppLifecycleState(AppLifecycleState state) {
    _processLifecycle.handleAppLifecycleState(state);
    if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.detached) {
      unawaited(WorkerEventRecorder.instance?.persistNow());
    }
    // paused is the screen turning off. The assignment loop keeps polling.
    // The foreground service holds the CPU and Wi-Fi until the screen is back.
    if (state == AppLifecycleState.resumed && !_disposed) {
      unawaited(refreshDeviceNetwork());
      if (isDeviceOffline) {
        return;
      }
      if (available) {
        // Android may have stopped the watch service. Bring it back while
        // the activity is allowed to start a foreground service.
        unawaited(_platform.allowExecutionWhileLocked());
        unawaited(_platform.startAssignmentWatch());
      }
      _kickAssignmentLoopIfStalled();
      if (_awaitingInstallPermission && !_appUpdateInFlight) {
        _awaitingInstallPermission = false;
        unawaited(installOfferedAppUpdate());
      } else if (appUpdateFromPlay && !_appUpdateInFlight) {
        unawaited(_resumePlayAppUpdate());
      }
      unawaited(_renewLoginOnEntry());
    }
  }

  void _offerPlayAppUpdate(PlayAppUpdateOffer play) {
    _offeredAppRelease = null;
    appUpdateFromPlay = true;
    appUpdateVersionName = null;
    appUpdateNotes = play.versionCode > 0
        ? 'Google Play will install build ${play.versionCode}.'
        : 'Google Play will install this update.';
    appUpdateMandatory = true;
    appUpdatePhase = WorkerAppUpdatePhase.available;
    appUpdateError = null;
    appUpdateProgress = 0;
    appUpdateBytesDone = 0;
    appUpdateBytesTotal = 0;
    appUpdateNotice = null;
  }

  Future<void> _applyPublishedModelUpdate(
    Map<String, dynamic> payload,
    InstalledAppVersion? installed,
  ) async {
    _installedModelSha256 ??= await _readInstalledModelSha();
    if (_disposed) {
      return;
    }
    final decision = decideWorkerUpdates(
      catalog: WorkerUpdateCatalog.fromJson(payload),
      installedApp: installed,
      installedModelSha256: _installedModelSha256,
      modelReady: isGemmaReady,
    );
    if (decision.model == null) {
      _clearModelUpdateOffer();
    } else {
      _rememberModelUpdate(decision.model!);
    }
  }

  void _rememberModelUpdate(WorkerModelRelease release) {
    _offeredModelRelease = release;
    modelUpdateLabel = release.fileName;
    modelUpdateNotes = release.notes;
    modelUpdateNeedsNewerApp = !release.canInstallOnThisApp;
    modelUpdatePhase = WorkerAppUpdatePhase.available;
    modelUpdateError = modelUpdateNeedsNewerApp
        ? modelUpdateNeedsNewerAppMessage
        : null;
  }

  Future<void> _installPlayAppUpdate() async {
    _appUpdateInFlight = true;
    appUpdatePhase = WorkerAppUpdatePhase.installing;
    appUpdateError = null;
    appUpdateNotice = null;
    notifyListeners();
    try {
      await _platform.startPlayAppUpdate();
      if (_disposed) {
        return;
      }
      appUpdatePhase = WorkerAppUpdatePhase.available;
      appUpdateNotice = 'Confirm the Google Play screen to finish the update.';
    } on PlatformException catch (error) {
      appUpdatePhase = WorkerAppUpdatePhase.failed;
      appUpdateError = error.message ?? 'Could not open Google Play.';
    } catch (error, stackTrace) {
      _logError('Google Play update failed', error, stackTrace);
      appUpdatePhase = WorkerAppUpdatePhase.failed;
      appUpdateError = 'Could not open Google Play.';
    } finally {
      _appUpdateInFlight = false;
      if (!_disposed) {
        notifyListeners();
      }
    }
  }

  Future<void> _resumePlayAppUpdate() async {
    final play = await _platform.checkPlayAppUpdate();
    if (_disposed || !appUpdateFromPlay || _appUpdateInFlight) {
      return;
    }
    if (play == null) {
      return;
    }
    if (!play.available) {
      _clearAppUpdateOffer();
      return;
    }
    if (play.inProgress || play.downloaded) {
      await _installPlayAppUpdate();
    }
  }

  void _onPlayAppUpdateResult(String status) {
    if (_disposed || !appUpdateFromPlay) {
      return;
    }
    switch (status) {
      case 'canceled':
        appUpdatePhase = WorkerAppUpdatePhase.available;
        appUpdateNotice = null;
        appUpdateError =
            'The Google Play update was not finished. Tap Update again.';
      case 'accepted':
        appUpdatePhase = WorkerAppUpdatePhase.available;
        appUpdateError = null;
        appUpdateNotice = 'Google Play is installing the update.';
      default:
        appUpdatePhase = WorkerAppUpdatePhase.failed;
        appUpdateNotice = null;
        appUpdateError = 'Google Play could not install the update.';
    }
    notifyListeners();
  }

  void _onAppInstallFailed(String? message) {
    if (_disposed || !showsAppUpdateCard) {
      return;
    }
    _awaitingInstallPermission = false;
    appUpdatePhase = WorkerAppUpdatePhase.failed;
    appUpdateNotice = null;
    final detail = message?.trim();
    appUpdateError = detail == null || detail.isEmpty
        ? 'Could not install the update.'
        : detail;
    notifyListeners();
  }

  Future<void> _renewLoginOnEntry() async {
    if (_disposed || needsEmailSignIn) {
      return;
    }
    await _renewEmailSession();
    await _slideWorkerAccessToken();
  }

  Future<void> _renewEmailSession() async {
    final session = emailSession;
    if (session == null || !session.isActiveAt(ServerClock.now())) {
      return;
    }
    final cookie = session.sessionCookie;
    if (cookie == null || cookie.isEmpty) {
      return;
    }
    try {
      final result = await _emailAuthClient().renewSession(
        sessionCookie: cookie,
        csrfToken: session.csrfToken,
      );
      final updated = WorkerEmailSession(
        email: session.email,
        sessionPublicId: result.sessionPublicId,
        expiresAtUtc: result.expiresAtUtc,
        sessionCookie: result.sessionCookie ?? cookie,
        csrfToken: result.csrfToken ?? session.csrfToken,
      );
      await _emailSessionStore.write(updated);
      if (_disposed) {
        return;
      }
      emailSession = updated;
      notifyListeners();
    } catch (error) {
      _logTask('Email session renewal failed: $error');
    }
  }

  Future<void> _slideWorkerAccessToken() async {
    if (hasManualCredentials || !workerEnrolled || _disposed) {
      return;
    }
    try {
      final session = await _sessionLifecycle.slideAccessToken();
      if (_disposed) {
        return;
      }
      if (session == null) {
        await _ensureWorkerSession();
        return;
      }
      _applyWorkerSession(session);
    } catch (error, stackTrace) {
      _logError('Worker access token renewal failed', error, stackTrace);
    }
  }

  Map<String, Object?> get processLifecycleTelemetry =>
      _processLifecycle.toTelemetry();

  // ---------------------------------------------------------------------------
  // Dispose
  // ---------------------------------------------------------------------------

  @override
  void dispose() {
    _disposed = true;
    _deviceNetworkTimer?.cancel();
    _deviceNetworkTimer = null;
    _enrollmentRetryTimer?.cancel();
    _stopLiveHeartbeat();

    stopAutoAssignmentLoop();

    unawaited(
      _processLifecycle.markProcessTerminated(reason: 'controller_disposed'),
    );

    final recorder = WorkerEventRecorder.instance;
    if (recorder != null) {
      recorder.dispose();
      unawaited(recorder.persistNow());
    }

    _api.close();

    _http.close();

    super.dispose();
  }
}
