/*
 * Minimal JNI binding over libzstd's streaming decompressor, used to install
 * signed model packages. Every buffer position and limit from Java is checked
 * against the real direct-buffer capacity before libzstd sees it.
 */
#include <jni.h>
#include <stdint.h>

#include "zstd.h"
#include "zstd_errors.h"

#define BAD_ARGUMENT (-100000L)

JNIEXPORT jlong JNICALL
Java_io_edgemint_edgemint_1worker_NativeZstd_create(JNIEnv *env, jclass clazz) {
    (void)env;
    (void)clazz;
    return (jlong)(intptr_t)ZSTD_createDCtx();
}

JNIEXPORT void JNICALL
Java_io_edgemint_edgemint_1worker_NativeZstd_free(JNIEnv *env, jclass clazz, jlong ctx) {
    (void)env;
    (void)clazz;
    if (ctx != 0) ZSTD_freeDCtx((ZSTD_DCtx *)(intptr_t)ctx);
}

/* Clears session and parameters, then applies the window limit again. */
JNIEXPORT jlong JNICALL
Java_io_edgemint_edgemint_1worker_NativeZstd_reset(
    JNIEnv *env, jclass clazz, jlong ctx, jint windowLogMax) {
    (void)env;
    (void)clazz;
    if (ctx == 0) return BAD_ARGUMENT;
    ZSTD_DCtx *dctx = (ZSTD_DCtx *)(intptr_t)ctx;
    size_t r = ZSTD_DCtx_reset(dctx, ZSTD_reset_session_and_parameters);
    if (ZSTD_isError(r)) return -(jlong)ZSTD_getErrorCode(r);
    r = ZSTD_DCtx_setParameter(dctx, ZSTD_d_windowLogMax, windowLogMax);
    if (ZSTD_isError(r)) return -(jlong)ZSTD_getErrorCode(r);
    return 0;
}

/*
 * One ZSTD_decompressStream call. Writes the new source and destination
 * positions to positions[0..1]. Returns 0 when a frame is complete and fully
 * flushed, a positive hint while more is needed, or a negative error code.
 */
JNIEXPORT jlong JNICALL
Java_io_edgemint_edgemint_1worker_NativeZstd_decompress(
    JNIEnv *env, jclass clazz, jlong ctx,
    jobject dst, jint dstPos, jint dstLimit,
    jobject src, jint srcPos, jint srcLimit,
    jintArray positions) {
    (void)clazz;
    if (ctx == 0 || dst == NULL || src == NULL || positions == NULL) return BAD_ARGUMENT;
    if ((*env)->GetArrayLength(env, positions) < 2) return BAD_ARGUMENT;
    char *dstPtr = (char *)(*env)->GetDirectBufferAddress(env, dst);
    char *srcPtr = (char *)(*env)->GetDirectBufferAddress(env, src);
    jlong dstCap = (*env)->GetDirectBufferCapacity(env, dst);
    jlong srcCap = (*env)->GetDirectBufferCapacity(env, src);
    if (dstPtr == NULL || srcPtr == NULL || dstCap < 0 || srcCap < 0) return BAD_ARGUMENT;
    if (dstPos < 0 || dstPos > dstLimit || (jlong)dstLimit > dstCap) return BAD_ARGUMENT;
    if (srcPos < 0 || srcPos > srcLimit || (jlong)srcLimit > srcCap) return BAD_ARGUMENT;

    ZSTD_outBuffer out = {dstPtr, (size_t)dstLimit, (size_t)dstPos};
    ZSTD_inBuffer in = {srcPtr, (size_t)srcLimit, (size_t)srcPos};
    size_t r = ZSTD_decompressStream((ZSTD_DCtx *)(intptr_t)ctx, &out, &in);
    jint updated[2] = {(jint)in.pos, (jint)out.pos};
    (*env)->SetIntArrayRegion(env, positions, 0, 2, updated);
    if (ZSTD_isError(r)) return -(jlong)ZSTD_getErrorCode(r);
    return (jlong)r;
}

JNIEXPORT jstring JNICALL
Java_io_edgemint_edgemint_1worker_NativeZstd_errorName(JNIEnv *env, jclass clazz, jlong code) {
    (void)clazz;
    if (code == BAD_ARGUMENT) return (*env)->NewStringUTF(env, "invalid buffer arguments");
    return (*env)->NewStringUTF(env, ZSTD_getErrorString((ZSTD_ErrorCode)(-code)));
}

JNIEXPORT jstring JNICALL
Java_io_edgemint_edgemint_1worker_NativeZstd_versionString(JNIEnv *env, jclass clazz) {
    (void)clazz;
    return (*env)->NewStringUTF(env, ZSTD_versionString());
}
