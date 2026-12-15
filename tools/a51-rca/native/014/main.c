/* LiteRT-LM 0.14.0 diagnostic. CPU only.
 * The package header does not declare set_num_threads. This file does not
 * call it. The benchmark protocol keeps 0.14 on the native default.
 */
#include <dlfcn.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "engine.h"

static void on_chunk(void* data, const char* chunk, bool is_final, const char* error_msg);

/* The 0.14 header still shows a public sampler struct. The shipped .so
 * exports the opaque create/set functions the Dart client calls. */
LiteRtLmSamplerParams* litert_lm_sampler_params_create(int type);
void litert_lm_sampler_params_delete(LiteRtLmSamplerParams* params);
void litert_lm_sampler_params_set_top_k(LiteRtLmSamplerParams* params, int top_k);
void litert_lm_sampler_params_set_top_p(LiteRtLmSamplerParams* params, float top_p);
void litert_lm_sampler_params_set_temperature(LiteRtLmSamplerParams* params, float temperature);
void litert_lm_sampler_params_set_seed(LiteRtLmSamplerParams* params, int seed);

static long long mono_us(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (long long)ts.tv_sec * 1000000LL + ts.tv_nsec / 1000LL;
}

static void mark(const char* name, long long start) {
  fprintf(stderr, "MARK %s %lld\n", name, mono_us() - start);
}

static void usage(void) {
  fprintf(stderr,
          "a51_rca_014 --probe-symbols | --model PATH --context N --output N "
          "--cache DIR [--mode sync|async]\n");
}

static int probe_symbols(const char* lib_path) {
  void* lib = dlopen(lib_path, RTLD_NOW | RTLD_LOCAL);
  if (lib == NULL) {
    printf("{\"schema\":\"a51-rca-symbols-v2\",\"runtime\":\"0.14.0\","
           "\"dlopen\":\"failed\",\"error\":\"%s\"}\n",
           dlerror());
    return 2;
  }
  const char* names[] = {
      "litert_lm_engine_create",
      "litert_lm_engine_settings_set_num_threads",
      "litert_lm_engine_settings_set_prefill_chunk_size",
      "litert_lm_engine_settings_set_enable_speculative_decoding",
      "litert_lm_engine_settings_set_enable_ynnpack",
      "litert_lm_session_run_prefill",
      "litert_lm_session_run_decode",
      "litert_lm_session_run_decode_async",
      "litert_lm_sampler_params_create",
  };
  printf("{\"schema\":\"a51-rca-symbols-v2\",\"runtime\":\"0.14.0\",\"symbols\":{");
  for (size_t i = 0; i < sizeof(names) / sizeof(names[0]); i++) {
    void* sym = dlsym(lib, names[i]);
    printf("%s\"%s\":%s", i ? "," : "", names[i], sym ? "true" : "false");
  }
  printf("}}\n");
  dlclose(lib);
  return 0;
}

static void on_chunk(void* data, const char* chunk, bool is_final, const char* error_msg) {
  int* saw = (int*)data;
  if (error_msg != NULL && error_msg[0] != '\0') {
    fprintf(stderr, "ASYNC_ERROR %s\n", error_msg);
  }
  if (chunk != NULL && chunk[0] != '\0') {
    fprintf(stderr, "CALLBACK_TEXT %s\n", chunk);
    *saw = 1;
  }
  if (is_final) {
    *saw = 2;
  }
}

int main(int argc, char** argv) {
  const char* model = NULL;
  const char* cache = NULL;
  const char* lib = NULL;
  const char* mode = "sync";
  int context = 1024;
  int output = 1;
  int probe = 0;
  int threads = -1;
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
    } else if (strcmp(argv[i], "--mode") == 0 && i + 1 < argc) {
      mode = argv[++i];
    } else if (strcmp(argv[i], "--threads") == 0 && i + 1 < argc) {
      threads = atoi(argv[++i]);
    } else {
      usage();
      return 2;
    }
  }
  if (lib == NULL) {
    fprintf(stderr, "missing --lib\n");
    return 2;
  }
  if (probe) {
    return probe_symbols(lib);
  }
  if (threads != -1) {
    fprintf(stderr,
            "0.14 benchmark keeps the native thread default. "
            "The symbol may exist, but this protocol does not call it.\n");
    return 3;
  }
  if (context < 1024) {
    fprintf(stderr, "context %d is below the 1024 floor\n", context);
    return 3;
  }
  if (model == NULL || cache == NULL) {
    usage();
    return 2;
  }

  const long long start = mono_us();
  mark("ENGINE_INIT_START", start);
  LiteRtLmEngineSettings* settings =
      litert_lm_engine_settings_create(model, "cpu", NULL, NULL);
  if (settings == NULL) {
    fprintf(stderr, "settings_create failed\n");
    return 4;
  }
  litert_lm_engine_settings_set_max_num_tokens(settings, context);
  litert_lm_engine_settings_enable_benchmark(settings);
  litert_lm_engine_settings_set_cache_dir(settings, cache);
  litert_lm_engine_settings_set_enable_speculative_decoding(settings, false);
  LiteRtLmEngine* engine = litert_lm_engine_create(settings);
  litert_lm_engine_settings_delete(settings);
  if (engine == NULL) {
    fprintf(stderr, "engine_create failed\n");
    return 4;
  }
  mark("ENGINE_INIT_END", start);

  LiteRtLmSamplerParams* sampler = litert_lm_sampler_params_create(2);
  if (sampler == NULL) {
    fprintf(stderr, "sampler_params_create failed\n");
    litert_lm_engine_delete(engine);
    return 4;
  }
  litert_lm_sampler_params_set_top_k(sampler, 20);
  litert_lm_sampler_params_set_top_p(sampler, 0.8f);
  litert_lm_sampler_params_set_temperature(sampler, 0.1f);
  litert_lm_sampler_params_set_seed(sampler, 1);
  LiteRtLmSessionConfig* session_config = litert_lm_session_config_create();
  litert_lm_session_config_set_sampler_params(session_config, sampler);
  litert_lm_sampler_params_delete(sampler);
  litert_lm_session_config_set_max_output_tokens(session_config, output);
  mark("SESSION_CREATE_START", start);
  LiteRtLmSession* session = litert_lm_engine_create_session(engine, session_config);
  litert_lm_session_config_delete(session_config);
  mark("SESSION_CREATE_END", start);
  if (session == NULL) {
    litert_lm_engine_delete(engine);
    return 4;
  }

  const char* prompt = "Reply with the word ok.";
  mark("TOKENIZATION_START", start);
  LiteRtLmTokenizeResult* tokens = litert_lm_engine_tokenize(engine, prompt);
  int token_count = 0;
  if (tokens != NULL) {
    token_count = (int)litert_lm_tokenize_result_get_num_tokens(tokens);
    litert_lm_tokenize_result_delete(tokens);
  }
  mark("TOKENIZATION_END", start);

  LiteRtLmInputData input = {
      .type = kLiteRtLmInputDataTypeText,
      .data = prompt,
      .size = strlen(prompt),
  };
  mark("PREFILL_START", start);
  int prefill = litert_lm_session_run_prefill(session, &input, 1);
  mark("PREFILL_END", start);
  if (prefill != 0) {
    fprintf(stderr, "prefill status %d\n", prefill);
    litert_lm_session_delete(session);
    litert_lm_engine_delete(engine);
    return 4;
  }

  mark("DECODE_START", start);
  const char* text = "";
  if (strcmp(mode, "async") == 0) {
    int saw = 0;
    int async_status = litert_lm_session_run_decode_async(session, on_chunk, &saw);
    fprintf(stderr, "DECODE_ASYNC_START_STATUS %d\n", async_status);
    /* The 0.14 async call is non-blocking. This diagnostic does not spin. */
    mark("DECODE_ASYNC_DISPATCHED", start);
  } else {
    LiteRtLmResponses* responses = litert_lm_session_run_decode(session);
    mark("DECODE_END", start);
    if (responses != NULL) {
      const char* got = litert_lm_responses_get_response_text_at(responses, 0);
      if (got != NULL) {
        text = got;
      }
      fprintf(stderr, "VISIBLE %s\n", text);
      litert_lm_responses_delete(responses);
    }
  }
  printf("{\"schema\":\"a51-rca-benchmark-v2\",\"runtime\":\"0.14.0\","
         "\"deviceExecution\":\"HOST_OR_DEVICE\",\"context\":%d,\"output\":%d,"
         "\"threadsEffective\":\"native-default\",\"tokenCount\":%d,"
         "\"mode\":\"%s\"}\n",
         context, output, token_count, mode);
  mark("NATIVE_TERMINATED", start);
  litert_lm_session_delete(session);
  litert_lm_engine_delete(engine);
  return 0;
}
