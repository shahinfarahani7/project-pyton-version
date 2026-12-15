import 'dart:async';
import 'dart:convert';
import 'dart:ffi';
import 'dart:io';
import 'dart:isolate';

// flutter_gemma_litertlm 1.3.1 does not export LiteRtLmBindings.
// ignore: implementation_imports
import 'package:flutter_gemma_litertlm/src/ffi/litert_lm_bindings.dart';

import 'a51_rca_harness.dart';

/// Direct LiteRT-LM 0.14.0 runner for the diagnostic harness.
///
/// CPU only. Vision and audio backends stay null. Speculative decoding is
/// forced off. There is no thread-count argument on this runtime.
class A51RcaLitertNative implements A51RcaNative {
  LiteRtLmBindings? _bindings;
  void Function(Pointer<Char>)? _freeProxyString;
  Pointer<Void> Function(
    Pointer<NativeFunction<_StreamCallback>>,
    Pointer<Void>,
    Pointer<Pointer<NativeFunction<_StreamCallback>>>,
  )? _createProxy;
  Pointer<LiteRtLmEngine>? _engine;
  Pointer<LiteRtLmSession>? _session;
  Pointer<LiteRtLmConversation>? _conversation;

  @override
  bool get engineOpen => _engine != null && _engine!.address != 0;

  @override
  Future<void> openEngine({
    required String modelPath,
    required int contextTokens,
    required String cacheDir,
    required String backend,
    required bool speculativeDecoding,
    String? visionBackend,
    String? audioBackend,
    int? prefillChunkSize,
  }) async {
    if (backend != 'cpu') {
      throw StateError('Diagnostic backend must be cpu.');
    }
    if (speculativeDecoding) {
      throw StateError('Diagnostic speculative decoding must stay off.');
    }
    if (visionBackend != null || audioBackend != null) {
      throw StateError('Diagnostic engine is text-only.');
    }
    if (contextTokens < 1024) {
      throw StateError(
        'Context $contextTokens is below the resolved 1024 floor.',
      );
    }
    if (!Platform.isAndroid || Abi.current() != Abi.androidArm64) {
      throw UnsupportedError(
        'This diagnostic loads libLiteRtLm.so on android arm64 only '
        '(current ${Platform.operatingSystem} ${Abi.current()}).',
      );
    }
    final bindings = _loadBindings();
    final model = _cString(modelPath);
    final cpu = _cString('cpu');
    final cache = _cString(cacheDir);
    Pointer<LiteRtLmEngineSettings>? settings;
    try {
      settings = bindings.litert_lm_engine_settings_create(
        model,
        cpu,
        Pointer<Char>.fromAddress(0),
        Pointer<Char>.fromAddress(0),
      );
      if (settings.address == 0) {
        throw StateError('litert_lm_engine_settings_create returned null');
      }
      bindings.litert_lm_engine_settings_set_max_num_tokens(
        settings,
        contextTokens,
      );
      bindings.litert_lm_engine_settings_enable_benchmark(settings);
      bindings.litert_lm_engine_settings_set_cache_dir(settings, cache);
      bindings.litert_lm_engine_settings_set_enable_speculative_decoding(
        settings,
        false,
      );
      if (prefillChunkSize != null) {
        bindings.litert_lm_engine_settings_set_prefill_chunk_size(
          settings,
          prefillChunkSize,
        );
      }
      final settingsAddress = settings.address;
      final address = await Isolate.run(() => _engineCreate(settingsAddress));
      if (address == 0) {
        throw StateError('litert_lm_engine_create returned null');
      }
      _engine = Pointer<LiteRtLmEngine>.fromAddress(address);
    } finally {
      final created = settings;
      if (created != null && created.address != 0) {
        bindings.litert_lm_engine_settings_delete(created);
      }
      _free(model);
      _free(cpu);
      _free(cache);
    }
  }

  @override
  Future<List<int>> tokenize(String text) async {
    final engine = _requireEngine();
    final ptr = _cString(text);
    final engineAddress = engine.address;
    final textAddress = ptr.address;
    try {
      return await Isolate.run(() => _tokenize(engineAddress, textAddress));
    } finally {
      _free(ptr);
    }
  }

  @override
  Future<void> openSession({required int maxOutputTokens}) async {
    final engine = _requireEngine();
    final config = _outputConfig(maxOutputTokens);
    final engineAddress = engine.address;
    final configAddress = config.address;
    try {
      final address = await Isolate.run(
        () => _createSession(engineAddress, configAddress),
      );
      if (address == 0) {
        throw StateError('litert_lm_engine_create_session returned null');
      }
      _session = Pointer<LiteRtLmSession>.fromAddress(address);
    } finally {
      _bindings!.litert_lm_session_config_delete(config);
    }
  }

  @override
  Future<void> openConversation({required int maxOutputTokens}) async {
    final engine = _requireEngine();
    final sessionConfig = _outputConfig(maxOutputTokens);
    final bindings = _bindings!;
    final conversationConfig = bindings.litert_lm_conversation_config_create();
    if (conversationConfig.address == 0) {
      bindings.litert_lm_session_config_delete(sessionConfig);
      throw StateError('litert_lm_conversation_config_create returned null');
    }
    bindings.litert_lm_conversation_config_set_session_config(
      conversationConfig,
      sessionConfig,
    );
    final engineAddress = engine.address;
    final configAddress = conversationConfig.address;
    try {
      final address = await Isolate.run(
        () => _createConversation(engineAddress, configAddress),
      );
      if (address == 0) {
        throw StateError('litert_lm_conversation_create returned null');
      }
      _conversation = Pointer<LiteRtLmConversation>.fromAddress(address);
    } finally {
      bindings.litert_lm_session_config_delete(sessionConfig);
      bindings.litert_lm_conversation_config_delete(conversationConfig);
    }
  }

  @override
  Future<void> runPrefill(String text) async {
    final session = _session;
    if (session == null || session.address == 0) {
      throw StateError('session is not open');
    }
    final encoded = utf8.encode(text);
    final textPtr = _cString(text);
    final input = _oneInput(textPtr, encoded.length);
    final sessionAddress = session.address;
    final inputAddress = input.address;
    try {
      final code = await Isolate.run(
        () => _runPrefill(sessionAddress, inputAddress),
      );
      if (code != 0) {
        throw StateError('litert_lm_session_run_prefill returned $code');
      }
    } finally {
      _free(textPtr);
      _free(input);
    }
  }

  @override
  Future<String> runDecode() async {
    final session = _session;
    if (session == null || session.address == 0) {
      throw StateError('session is not open');
    }
    final sessionAddress = session.address;
    return Isolate.run(() => _runDecode(sessionAddress));
  }

  @override
  Future<String> sendBlocking(String messageJson) async {
    final conversation = _conversation;
    if (conversation == null || conversation.address == 0) {
      throw StateError('conversation is not open');
    }
    final message = _cString(messageJson);
    final conversationAddress = conversation.address;
    final messageAddress = message.address;
    try {
      return await Isolate.run(
        () => _sendBlocking(conversationAddress, messageAddress),
      );
    } finally {
      _free(message);
    }
  }

  @override
  Future<void> sendStream(
    String messageJson,
    void Function(String chunk) onChunk,
  ) async {
    final conversation = _conversation;
    final bindings = _bindings;
    final createProxy = _createProxy;
    final freeProxyString = _freeProxyString;
    if (conversation == null ||
        conversation.address == 0 ||
        bindings == null ||
        createProxy == null ||
        freeProxyString == null) {
      throw StateError('conversation stream is not available');
    }
    final message = _cString(messageJson);
    final completer = Completer<void>();
    late final NativeCallable<_StreamCallback> callable;
    var callableClosed = false;
    void closeCallable() {
      if (callableClosed) {
        return;
      }
      callableClosed = true;
      callable.close();
    }

    callable = NativeCallable<_StreamCallback>.listener((
      Pointer<Void> data,
      Pointer<Char> chunk,
      int isFinal,
      Pointer<Char> errorMsg,
    ) {
      if (errorMsg.address != 0) {
        final error = _readCString(errorMsg);
        freeProxyString(errorMsg);
        closeCallable();
        if (!completer.isCompleted) {
          if (error.startsWith('CANCELLED')) {
            completer.complete();
          } else {
            completer.completeError(StateError(error));
          }
        }
        return;
      }
      if (chunk.address != 0) {
        final text = _readCString(chunk);
        freeProxyString(chunk);
        if (text.isNotEmpty) {
          onChunk(text);
        }
      }
      if (isFinal != 0) {
        closeCallable();
        if (!completer.isCompleted) {
          completer.complete();
        }
      }
    });

    final optional = bindings.litert_lm_conversation_optional_args_create();
    if (optional.address == 0) {
      closeCallable();
      _free(message);
      throw StateError(
        'litert_lm_conversation_optional_args_create returned null',
      );
    }
    final outProxy = _malloc(sizeOf<Pointer<Void>>());
    _zero(outProxy, sizeOf<Pointer<Void>>());
    final proxyData = createProxy(
      callable.nativeFunction,
      Pointer<Void>.fromAddress(0),
      outProxy.cast(),
    );
    final proxyFn = outProxy.cast<Pointer<NativeFunction<_StreamCallback>>>().value;
    _free(outProxy);
    try {
      final code = bindings.litert_lm_conversation_send_message_stream(
        conversation,
        message,
        Pointer<Char>.fromAddress(0),
        optional,
        proxyFn.cast(),
        proxyData,
      );
      if (code != 0) {
        throw StateError(
          'litert_lm_conversation_send_message_stream returned $code',
        );
      }
      await completer.future;
    } finally {
      bindings.litert_lm_conversation_optional_args_delete(optional);
      closeCallable();
      _free(message);
    }
  }

  @override
  Future<void> requestCancel() async {
    final bindings = _bindings;
    if (bindings == null) {
      return;
    }
    final conversation = _conversation;
    if (conversation != null && conversation.address != 0) {
      bindings.litert_lm_conversation_cancel_process(conversation);
      return;
    }
    final session = _session;
    if (session != null && session.address != 0) {
      bindings.litert_lm_session_cancel_process(session);
    }
  }

  @override
  Future<void> closeSession() async {
    final bindings = _bindings;
    final session = _session;
    _session = null;
    if (session != null && session.address != 0 && bindings != null) {
      bindings.litert_lm_session_delete(session);
    }
    final conversation = _conversation;
    _conversation = null;
    if (conversation != null && conversation.address != 0 && bindings != null) {
      bindings.litert_lm_conversation_delete(conversation);
    }
  }

  @override
  Future<void> closeEngine() async {
    await closeSession();
    final bindings = _bindings;
    final engine = _engine;
    _engine = null;
    if (engine != null && engine.address != 0 && bindings != null) {
      bindings.litert_lm_engine_delete(engine);
    }
  }

  @override
  double? timeToFirstTokenSeconds() {
    final bindings = _bindings;
    if (bindings == null) {
      return null;
    }
    final session = _session;
    final conversation = _conversation;
    final Pointer<LiteRtLmBenchmarkInfo> info;
    if (session != null && session.address != 0) {
      info = bindings.litert_lm_session_get_benchmark_info(session);
    } else if (conversation != null && conversation.address != 0) {
      info = bindings.litert_lm_conversation_get_benchmark_info(conversation);
    } else {
      return null;
    }
    if (info.address == 0) {
      return null;
    }
    try {
      return bindings.litert_lm_benchmark_info_get_time_to_first_token(info);
    } finally {
      bindings.litert_lm_benchmark_info_delete(info);
    }
  }

  LiteRtLmBindings _loadBindings() {
    final existing = _bindings;
    if (existing != null) {
      return existing;
    }
    final proxy = DynamicLibrary.open('libStreamProxy.so');
    final loadGlobal = proxy.lookupFunction<
      Pointer<Void> Function(Pointer<Char>),
      Pointer<Void> Function(Pointer<Char>)
    >('stream_proxy_load_global');
    final path = _cString('libLiteRtLm.so');
    final handle = loadGlobal(path);
    _free(path);
    if (handle.address == 0) {
      throw StateError(
        'Failed to load libLiteRtLm.so. LiteRT-LM 0.14.0 on Android '
        'requires API 30 or newer.',
      );
    }
    final bindings = LiteRtLmBindings(DynamicLibrary.open('libLiteRtLm.so'));
    _bindings = bindings;
    _createProxy = proxy.lookupFunction<
      Pointer<Void> Function(
        Pointer<NativeFunction<_StreamCallback>>,
        Pointer<Void>,
        Pointer<Pointer<NativeFunction<_StreamCallback>>>,
      ),
      Pointer<Void> Function(
        Pointer<NativeFunction<_StreamCallback>>,
        Pointer<Void>,
        Pointer<Pointer<NativeFunction<_StreamCallback>>>,
      )
    >('stream_proxy_create');
    _freeProxyString = proxy.lookupFunction<
      Void Function(Pointer<Char>),
      void Function(Pointer<Char>)
    >('stream_proxy_free_string');
    return bindings;
  }

  Pointer<LiteRtLmEngine> _requireEngine() {
    final engine = _engine;
    if (engine == null || engine.address == 0) {
      throw StateError('engine is not open');
    }
    return engine;
  }

  Pointer<LiteRtLmSessionConfig> _outputConfig(int maxOutputTokens) {
    final bindings = _bindings;
    if (bindings == null) {
      throw StateError('native library is not loaded');
    }
    final config = bindings.litert_lm_session_config_create();
    if (config.address == 0) {
      throw StateError('litert_lm_session_config_create returned null');
    }
    final sampler = bindings.litert_lm_sampler_params_create(2);
    bindings.litert_lm_sampler_params_set_top_k(sampler, 20);
    bindings.litert_lm_sampler_params_set_top_p(sampler, 0.8);
    bindings.litert_lm_sampler_params_set_temperature(sampler, 0.1);
    bindings.litert_lm_sampler_params_set_seed(sampler, 1);
    bindings.litert_lm_session_config_set_sampler_params(config, sampler);
    bindings.litert_lm_sampler_params_delete(sampler);
    bindings.litert_lm_session_config_set_max_output_tokens(
      config,
      maxOutputTokens,
    );
    return config;
  }
}

typedef _StreamCallback = Void Function(
  Pointer<Void> callbackData,
  Pointer<Char> chunk,
  Uint8 isFinal,
  Pointer<Char> errorMsg,
);

int _engineCreate(int settingsAddress) {
  final bindings = LiteRtLmBindings(DynamicLibrary.open('libLiteRtLm.so'));
  return bindings
      .litert_lm_engine_create(
        Pointer<LiteRtLmEngineSettings>.fromAddress(settingsAddress),
      )
      .address;
}

int _createSession(int engineAddress, int configAddress) {
  final bindings = LiteRtLmBindings(DynamicLibrary.open('libLiteRtLm.so'));
  return bindings
      .litert_lm_engine_create_session(
        Pointer<LiteRtLmEngine>.fromAddress(engineAddress),
        Pointer<LiteRtLmSessionConfig>.fromAddress(configAddress),
      )
      .address;
}

int _createConversation(int engineAddress, int configAddress) {
  final bindings = LiteRtLmBindings(DynamicLibrary.open('libLiteRtLm.so'));
  return bindings
      .litert_lm_conversation_create(
        Pointer<LiteRtLmEngine>.fromAddress(engineAddress),
        Pointer<LiteRtLmConversationConfig>.fromAddress(configAddress),
      )
      .address;
}

List<int> _tokenize(int engineAddress, int textAddress) {
  final bindings = LiteRtLmBindings(DynamicLibrary.open('libLiteRtLm.so'));
  final result = bindings.litert_lm_engine_tokenize(
    Pointer<LiteRtLmEngine>.fromAddress(engineAddress),
    Pointer<Char>.fromAddress(textAddress),
  );
  if (result.address == 0) {
    throw StateError('litert_lm_engine_tokenize returned null');
  }
  try {
    final count = bindings.litert_lm_tokenize_result_get_num_tokens(result);
    if (count < 0 || count > 100000) {
      throw StateError('unexpected tokenize count $count');
    }
    final ids = bindings.litert_lm_tokenize_result_get_tokens(result);
    final values = <int>[];
    for (var index = 0; index < count; index++) {
      values.add((ids + index).value);
    }
    return values;
  } finally {
    bindings.litert_lm_tokenize_result_delete(result);
  }
}

int _runPrefill(int sessionAddress, int inputAddress) {
  final bindings = LiteRtLmBindings(DynamicLibrary.open('libLiteRtLm.so'));
  return bindings.litert_lm_session_run_prefill(
    Pointer<LiteRtLmSession>.fromAddress(sessionAddress),
    Pointer<LiteRtLmInputData>.fromAddress(inputAddress),
    1,
  );
}

String _runDecode(int sessionAddress) {
  final bindings = LiteRtLmBindings(DynamicLibrary.open('libLiteRtLm.so'));
  final responses = bindings.litert_lm_session_run_decode(
    Pointer<LiteRtLmSession>.fromAddress(sessionAddress),
  );
  if (responses.address == 0) {
    throw StateError('litert_lm_session_run_decode returned null');
  }
  try {
    final text = bindings.litert_lm_responses_get_response_text_at(responses, 0);
    if (text.address == 0) {
      return '';
    }
    return _readCString(text);
  } finally {
    bindings.litert_lm_responses_delete(responses);
  }
}

String _sendBlocking(int conversationAddress, int messageAddress) {
  final bindings = LiteRtLmBindings(DynamicLibrary.open('libLiteRtLm.so'));
  final optional = bindings.litert_lm_conversation_optional_args_create();
  if (optional.address == 0) {
    throw StateError('litert_lm_conversation_optional_args_create returned null');
  }
  try {
    final response = bindings.litert_lm_conversation_send_message(
      Pointer<LiteRtLmConversation>.fromAddress(conversationAddress),
      Pointer<Char>.fromAddress(messageAddress),
      Pointer<Char>.fromAddress(0),
      optional,
    );
    if (response.address == 0) {
      throw StateError('litert_lm_conversation_send_message returned null');
    }
    try {
      final text = bindings.litert_lm_json_response_get_string(response);
      if (text.address == 0) {
        return '';
      }
      return _readCString(text);
    } finally {
      bindings.litert_lm_json_response_delete(response);
    }
  } finally {
    bindings.litert_lm_conversation_optional_args_delete(optional);
  }
}

Pointer<Uint8> _malloc(int size) {
  final malloc = DynamicLibrary.process()
      .lookupFunction<Pointer<Uint8> Function(IntPtr), Pointer<Uint8> Function(int)>(
        'malloc',
      );
  final allocated = malloc(size);
  if (allocated.address == 0) {
    throw StateError('malloc failed');
  }
  return allocated;
}

void _free(Pointer<NativeType> pointer) {
  if (pointer.address == 0) {
    return;
  }
  DynamicLibrary.process().lookupFunction<
    Void Function(Pointer<Void>),
    void Function(Pointer<Void>)
  >('free')(pointer.cast());
}

void _zero(Pointer<Uint8> pointer, int size) {
  for (var index = 0; index < size; index++) {
    (pointer + index).value = 0;
  }
}

Pointer<Char> _cString(String value) {
  final bytes = utf8.encode(value);
  final allocated = _malloc(bytes.length + 1);
  _zero(allocated, bytes.length + 1);
  for (var index = 0; index < bytes.length; index++) {
    (allocated + index).value = bytes[index];
  }
  return allocated.cast();
}

String _readCString(Pointer<Char> pointer) {
  if (pointer.address == 0) {
    return '';
  }
  final bytes = pointer.cast<Uint8>();
  final values = <int>[];
  for (var index = 0; index < 1000000; index++) {
    final unit = (bytes + index).value;
    if (unit == 0) {
      break;
    }
    values.add(unit);
  }
  return utf8.decode(values);
}

Pointer<LiteRtLmInputData> _oneInput(Pointer<Char> text, int size) {
  final bytes = sizeOf<LiteRtLmInputData>();
  final allocated = _malloc(bytes);
  _zero(allocated, bytes);
  final input = allocated.cast<LiteRtLmInputData>();
  input.ref.typeAsInt = LiteRtLmInputDataType.kLiteRtLmInputDataTypeText.value;
  input.ref.data = text.cast();
  input.ref.size = size;
  return input;
}
