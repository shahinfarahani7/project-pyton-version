/* LiteRT-LM 0.20.2 C API 1.0 diagnostic. CPU only.
 * Do not link this file against the 0.14 library.
 */
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "c/engine.h"

static long long mono_us(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (long long)ts.tv_sec * 1000000LL + ts.tv_nsec / 1000LL;
}

static void mark(const char* name, long long start) {
  fprintf(stderr, "MARK %s %lld\n", name, mono_us() - start);
}

static int fail(LiteRtLmStatusCode code, const char* what) {
  fprintf(stderr, "%s status %d\n", what, (int)code);
  return 4;
}

static int probe_symbols(const char* lib_path) {
  void* lib = dlopen(lib_path, RTLD_NOW | RTLD_LOCAL);
  if (lib == NULL) {
    printf("{\"schema\":\"a51-rca-symbols-v2\",\"runtime\":\"0.20.2\","
           "\"dlopen\":\"failed\"}\n");
    return 2;
  }
  const char* names[] = {
      "litert_lm_engine_create",
      "litert_lm_engine_settings_set_num_threads",
      "litert_lm_engine_settings_set_enable_ynnpack",
      "litert_lm_engine_settings_set_prefill_chunk_size",
      "litert_lm_session_run_prefill",
      "litert_lm_session_run_decode",
      "litert_lm_get_api_version",
  };
  printf("{\"schema\":\"a51-rca-symbols-v2\",\"runtime\":\"0.20.2\",\"symbols\":{");
  for (size_t i = 0; i < sizeof(names) / sizeof(names[0]); i++) {
    void* sym = dlsym(lib, names[i]);
    printf("%s\"%s\":%s", i ? "," : "", names[i], sym ? "true" : "false");
  }
  printf("}}\n");
  dlclose(lib);
  return 0;
}

int main(int argc, char** argv) {
  const char* model = NULL;
  const char* cache = NULL;
  const char* lib = NULL;
  int context = 1024;
  int output = 1;
  int threads = -1;
  int probe = 0;
  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--probe-symbols") == 0) {
      probe = 1;
    } else if (strcmp(argv[i], "--model") == 0 && i + 1 < argc) {
      model = argv[++i];
    } else if (strcmp(argv[i], "--cache") == 0 && i + 1 < argc) {
      cache = argv[++i];
    } else if (strcmp(argv[i], "--lib") == 0 && i + 1 < argc) {
      lib = argv[++i];
    } else if (strcmp(argv[i], "--context") == 0 && i + 1 < argc) {
      context = atoi(argv[++i]);
    } else if (strcmp(argv[i], "--output") == 0 && i + 1 < argc) {
      output = atoi(argv[++i]);
    } else if (strcmp(argv[i], "--threads") == 0 && i + 1 < argc) {
      threads = atoi(argv[++i]);
    } else {
      fprintf(stderr, "bad argument\n");
      return 2;
    }
  }
  if (lib == NULL) {
    return 2;
  }
  if (probe) {
    return probe_symbols(lib);
  }
  if (context < 1024 || model == NULL || cache == NULL) {
    fprintf(stderr, "need model, cache, and context >= 1024\n");
    return 3;
  }
  const long long start = mono_us();
  mark("ENGINE_INIT_START", start);
  LiteRtLmEngineSettings* settings = NULL;
  LiteRtLmStatusCode status = litert_lm_engine_settings_create(
      model, "cpu", NULL, NULL, &settings);
  if (status != kLiteRtLmStatusOk || settings == NULL) {
    return fail(status, "settings_create");
  }
  status = litert_lm_engine_settings_set_max_num_tokens(settings, context);
  if (status != kLiteRtLmStatusOk) {
    return fail(status, "max_num_tokens");
  }
  status = litert_lm_engine_settings_set_cache_dir(settings, cache);
  if (status != kLiteRtLmStatusOk) {
    return fail(status, "cache_dir");
  }
  status = litert_lm_engine_settings_set_enable_speculative_decoding(settings, false);
  if (status != kLiteRtLmStatusOk) {
    return fail(status, "speculative");
  }
  if (threads > 0) {
    status = litert_lm_engine_settings_set_num_threads(settings, threads);
    if (status != kLiteRtLmStatusOk) {
      return fail(status, "num_threads");
    }
  }
  LiteRtLmEngine* engine = NULL;
  status = litert_lm_engine_create(settings, &engine);
  litert_lm_engine_settings_delete(settings);
  if (status != kLiteRtLmStatusOk || engine == NULL) {
    return fail(status, "engine_create");
  }
  mark("ENGINE_INIT_END", start);

  LiteRtLmSamplerParams* sampler = NULL;
  status = litert_lm_sampler_params_create(kLiteRtLmSamplerTypeTopP, &sampler);
  if (status != kLiteRtLmStatusOk) {
    return fail(status, "sampler");
  }
  litert_lm_sampler_params_set_top_k(sampler, 20);
  litert_lm_sampler_params_set_top_p(sampler, 0.8f);
  litert_lm_sampler_params_set_temperature(sampler, 0.1f);
  litert_lm_sampler_params_set_seed(sampler, 1);
  LiteRtLmSessionConfig* session_config = NULL;
  status = litert_lm_session_config_create(&session_config);
  if (status != kLiteRtLmStatusOk) {
    return fail(status, "session_config");
  }
  litert_lm_session_config_set_sampler_params(session_config, sampler);
  litert_lm_session_config_set_max_output_tokens(session_config, output);
  litert_lm_sampler_params_delete(sampler);
  mark("SESSION_CREATE_START", start);
  LiteRtLmSession* session = NULL;
  status = litert_lm_engine_create_session(engine, session_config, &session);
  litert_lm_session_config_delete(session_config);
  mark("SESSION_CREATE_END", start);
  if (status != kLiteRtLmStatusOk || session == NULL) {
    return fail(status, "create_session");
  }

  const char* prompt = "Reply with the word ok.";
  mark("TOKENIZATION_START", start);
  LiteRtLmTokenizeResult* token_result = NULL;
  status = litert_lm_engine_tokenize(engine, prompt, &token_result);
  size_t token_count = 0;
  if (status == kLiteRtLmStatusOk && token_result != NULL) {
    litert_lm_tokenize_result_get_num_tokens(token_result, &token_count);
    litert_lm_tokenize_result_delete(token_result);
  }
  mark("TOKENIZATION_END", start);

  LiteRtLmInputData* input = NULL;
  status = litert_lm_input_data_create(
      kLiteRtLmInputDataTypeText, prompt, strlen(prompt), &input);
  if (status != kLiteRtLmStatusOk) {
    return fail(status, "input");
  }
  const LiteRtLmInputData* inputs[] = {input};
  mark("PREFILL_START", start);
  status = litert_lm_session_run_prefill(session, inputs, 1);
  mark("PREFILL_END", start);
  litert_lm_input_data_delete(input);
  if (status != kLiteRtLmStatusOk) {
    return fail(status, "prefill");
  }
  mark("DECODE_START", start);
  LiteRtLmResponses* responses = NULL;
  status = litert_lm_session_run_decode(session, &responses);
  mark("DECODE_END", start);
  if (status != kLiteRtLmStatusOk) {
    return fail(status, "decode");
  }
  const char* text = NULL;
  if (responses != NULL) {
    litert_lm_responses_get_response_text_at(responses, 0, &text);
    if (text != NULL) {
      fprintf(stderr, "VISIBLE %s\n", text);
    }
    litert_lm_responses_delete(responses);
  }
  printf("{\"schema\":\"a51-rca-benchmark-v2\",\"runtime\":\"0.20.2\","
         "\"threadsRequested\":%d,\"context\":%d,\"output\":%d,"
         "\"tokenCount\":%zu,\"speculativeDecodingSetter\":false}\n",
         threads, context, output, token_count);
  mark("NATIVE_TERMINATED", start);
  litert_lm_session_delete(session);
  litert_lm_engine_delete(engine);
  return 0;
}
