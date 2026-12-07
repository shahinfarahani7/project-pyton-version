package io.edgemint.edgemint_worker

import java.io.Closeable
import java.nio.ByteBuffer

/** JNI functions in `src/main/cpp/edgemint_zstd_jni.c`. */
internal object NativeZstd {
    init {
        // JVM unit tests load a host build; release builds never read the property.
        val hostLibrary = if (BuildConfig.DEBUG) System.getProperty("edgemint.zstd.hostLibrary") else null
        if (hostLibrary != null) System.load(hostLibrary) else System.loadLibrary("edgemint_zstd")
    }

    @JvmStatic external fun create(): Long
    @JvmStatic external fun free(ctx: Long)
    @JvmStatic external fun reset(ctx: Long, windowLogMax: Int): Long
    @JvmStatic external fun decompress(
        ctx: Long,
        dst: ByteBuffer, dstPos: Int, dstLimit: Int,
        src: ByteBuffer, srcPos: Int, srcLimit: Int,
        positions: IntArray,
    ): Long
    @JvmStatic external fun errorName(code: Long): String
    @JvmStatic external fun versionString(): String
}

/** One libzstd decompression context driven with direct buffers. */
class ZstdStreamDecompressor : Closeable {
    private var ctx: Long = NativeZstd.create()
    private val positions = IntArray(2)

    init {
        if (ctx == 0L) throw ChunkDecodeException("NATIVE_ALLOCATION", "Could not allocate a zstd context")
    }

    /** Starts a new frame; the window limit is applied on every reset. */
    fun reset(windowLogMax: Int) {
        check(open())
        val code = NativeZstd.reset(ctx, windowLogMax)
        if (code != 0L) throw ChunkDecodeException("NATIVE_CONFIG", NativeZstd.errorName(code))
    }

    /** Returns true once the frame is complete and fully flushed. */
    fun decompress(dst: ByteBuffer, src: ByteBuffer): Boolean {
        check(open())
        require(dst.isDirect && src.isDirect)
        val result = NativeZstd.decompress(
            ctx, dst, dst.position(), dst.limit(), src, src.position(), src.limit(), positions,
        )
        if (result < 0) throw ChunkDecodeException("CORRUPT_FRAME", NativeZstd.errorName(result))
        (src as java.nio.Buffer).position(positions[0])
        (dst as java.nio.Buffer).position(positions[1])
        return result == 0L
    }

    private fun open() = ctx != 0L

    override fun close() {
        if (ctx != 0L) {
            NativeZstd.free(ctx)
            ctx = 0L
        }
    }

    companion object {
        fun libraryVersion(): String = NativeZstd.versionString()
    }
}
