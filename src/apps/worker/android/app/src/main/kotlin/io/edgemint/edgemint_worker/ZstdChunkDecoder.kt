package io.edgemint.edgemint_worker

import java.io.Closeable
import java.nio.Buffer
import java.nio.ByteBuffer
import java.nio.channels.FileChannel
import java.nio.channels.ReadableByteChannel
import java.security.MessageDigest

/** Positional writer; a [FileChannel] may write fewer bytes than asked. */
fun interface PositionalSink {
    fun write(source: ByteBuffer, position: Long): Int
}

class ChunkDecodeException(val code: String, message: String) : Exception(message)

class ChunkDecodeResult(val sha256: String, val bytesWritten: Long, val bytesRead: Long)

/**
 * Decodes exactly one standard zstd frame into [PositionalSink] at a fixed
 * offset, with fixed-size direct buffers and an incremental SHA-256.
 *
 * Accepts the input only if the frame completes, every input byte belongs to
 * it (no trailing, skippable or second frame) and exactly [expectedSize] bytes
 * come out. Nothing past [expectedSize] is ever written.
 */
class ZstdChunkDecoder(
    private val windowLogMax: Int,
    inputBufferBytes: Int = 128 * 1024,
    outputBufferBytes: Int = 1024 * 1024,
) : Closeable {
    private val ctx = ZstdStreamDecompressor()
    private val src: ByteBuffer = ByteBuffer.allocateDirect(inputBufferBytes)
    private val dst: ByteBuffer = ByteBuffer.allocateDirect(outputBufferBytes)

    fun decode(
        input: ReadableByteChannel,
        output: PositionalSink,
        offset: Long,
        expectedSize: Long,
        isCancelled: () -> Boolean,
    ): ChunkDecodeResult {
        require(offset >= 0 && expectedSize >= 0)
        ctx.reset(windowLogMax)
        val digest = MessageDigest.getInstance("SHA-256")
        // Buffer-typed calls: ByteBuffer's covariant overrides are missing
        // before API 34.
        val srcBuffer: Buffer = src
        val dstBuffer: Buffer = dst
        srcBuffer.clear()
        srcBuffer.flip()
        var written = 0L
        var read = 0L
        var eof = false
        var frameDone = false
        var idle = 0
        while (true) {
            if (isCancelled()) throw ChunkDecodeException("CANCELLED", "Decoding was cancelled")
            if (!src.hasRemaining() && !eof) {
                srcBuffer.clear()
                val n = input.read(src)
                srcBuffer.flip()
                if (n < 0) eof = true else read += n
            }
            if (frameDone) {
                if (src.hasRemaining()) {
                    throw ChunkDecodeException("TRAILING_DATA", "Data follows the zstd frame")
                }
                if (eof) break
                continue
            }
            val before = src.position()
            dstBuffer.clear()
            // Called with empty input too: the decoder may still hold output.
            val done = ctx.decompress(dst, src)
            dstBuffer.flip()
            val produced = dst.remaining()
            if (written + produced > expectedSize) {
                throw ChunkDecodeException("OUTPUT_TOO_LARGE", "Frame decodes to more than $expectedSize bytes")
            }
            if (produced > 0) {
                digest.update(dst.duplicate())
                writeFully(output, dst, offset + written)
                written += produced
            }
            if (done) {
                frameDone = true
            } else if (produced == 0 && src.position() == before) {
                if (eof && !src.hasRemaining()) {
                    throw ChunkDecodeException("TRUNCATED_FRAME", "Input ended inside the zstd frame")
                }
                if (++idle >= MAX_IDLE_CALLS) {
                    throw ChunkDecodeException("NO_PROGRESS", "zstd made no progress")
                }
            } else {
                idle = 0
            }
        }
        if (written != expectedSize) {
            throw ChunkDecodeException("OUTPUT_SIZE", "Frame decoded to $written bytes, expected $expectedSize")
        }
        return ChunkDecodeResult(hex(digest.digest()), written, read)
    }

    override fun close() {
        ctx.close()
    }

    companion object {
        private const val MAX_IDLE_CALLS = 3
        private const val MAX_IDLE_WRITES = 3

        fun writeFully(sink: PositionalSink, buffer: ByteBuffer, position: Long) {
            var at = position
            var idle = 0
            while (buffer.hasRemaining()) {
                val n = sink.write(buffer, at)
                if (n <= 0) {
                    if (++idle >= MAX_IDLE_WRITES) {
                        throw ChunkDecodeException("WRITE_FAILED", "Output accepted no bytes")
                    }
                    continue
                }
                idle = 0
                at += n
            }
        }

        fun hex(bytes: ByteArray): String =
            bytes.joinToString("") { "%02x".format(it.toInt() and 0xff) }
    }
}
