package io.edgemint.edgemint_worker

import com.github.luben.zstd.ZstdCompressCtx
import com.github.luben.zstd.ZstdOutputStream
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.ByteBuffer
import java.nio.channels.Channels
import java.nio.channels.ReadableByteChannel
import java.nio.file.Files
import java.security.MessageDigest
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.random.Random

class ZstdChunkDecoderTest {
    private lateinit var dir: File

    @Before
    fun setUp() {
        val hostLibrary = System.getProperty("edgemint.zstd.hostLibrary")
        assumeTrue(
            "host build of the libzstd JNI binding is not available",
            hostLibrary != null && File(hostLibrary).isFile,
        )
        dir = Files.createTempDirectory("zstd-chunk-test").toFile()
    }

    @After
    fun tearDown() {
        if (::dir.isInitialized) dir.deleteRecursively()
    }

    private fun data(size: Int, seed: Int = 1): ByteArray {
        // Compressible but not trivial, like model weights with structure.
        val random = Random(seed)
        return ByteArray(size) { i -> if (i % 4 == 0) random.nextInt().toByte() else (i / 97).toByte() }
    }

    private fun frame(bytes: ByteArray, checksum: Boolean = true): ByteArray =
        ZstdCompressCtx().use {
            it.setLevel(3)
            it.setChecksum(checksum)
            it.setContentSize(true)
            it.compress(bytes)
        }

    /** Streaming frame without a pledged size, so the header keeps the full window. */
    private fun windowFrame(bytes: ByteArray, windowLog: Int): ByteArray {
        val out = ByteArrayOutputStream()
        ZstdOutputStream(out).use {
            it.setWindowLog(windowLog)
            it.setChecksum(true)
            it.write(bytes)
        }
        return out.toByteArray()
    }

    private fun skippableFrame(payload: ByteArray): ByteArray =
        ByteBuffer.allocate(8 + payload.size).order(java.nio.ByteOrder.LITTLE_ENDIAN)
            .putInt(0x184D2A50).putInt(payload.size).put(payload).array()

    private fun sha256(bytes: ByteArray): String =
        ZstdChunkDecoder.hex(MessageDigest.getInstance("SHA-256").digest(bytes))

    private class MemorySink(size: Int, private val maxPerWrite: Int = Int.MAX_VALUE) : PositionalSink {
        val bytes = ByteArray(size)
        var calls = 0
        override fun write(source: ByteBuffer, position: Long): Int {
            calls++
            val n = minOf(source.remaining(), maxPerWrite)
            source.get(bytes, position.toInt(), n)
            return n
        }
    }

    /** Hands out at most [step] bytes per read, like a slow or fragmented source. */
    private class SlowChannel(bytes: ByteArray, private val step: Int) : ReadableByteChannel {
        private val inner = ByteBuffer.wrap(bytes)
        private var open = true
        override fun read(dst: ByteBuffer): Int {
            if (!inner.hasRemaining()) return -1
            val n = minOf(step, dst.remaining(), inner.remaining())
            val slice = inner.duplicate()
            slice.limit(inner.position() + n)
            dst.put(slice)
            inner.position(inner.position() + n)
            return n
        }
        override fun isOpen() = open
        override fun close() { open = false }
    }

    private fun decode(
        input: ByteArray,
        expectedSize: Long,
        sink: PositionalSink = MemorySink(expectedSize.toInt() + 64),
        decoder: ZstdChunkDecoder = ZstdChunkDecoder(24),
        channel: ReadableByteChannel = Channels.newChannel(input.inputStream()),
        cancelled: () -> Boolean = { false },
    ): ChunkDecodeResult = decoder.decode(channel, sink, 0, expectedSize, cancelled)

    private fun assertRejected(code: String, block: () -> Unit) {
        try {
            block()
            fail("expected $code")
        } catch (error: ChunkDecodeException) {
            assertEquals(error.message, code, error.code)
        }
    }

    @Test
    fun validSingleFrameDecodesWithIncrementalSha() {
        val original = data(3 * 1024 * 1024 + 17)
        val sink = MemorySink(original.size)
        val result = decode(frame(original), original.size.toLong(), sink)
        assertArrayEquals(original, sink.bytes)
        assertEquals(sha256(original), result.sha256)
        assertEquals(original.size.toLong(), result.bytesWritten)
    }

    @Test
    fun writesAtTheGivenOffsetOnly() {
        val original = data(200_000)
        val target = File(dir, "model.installing")
        target.writeBytes(ByteArray(1000) { 7 })
        val source = File(dir, "chunk.zst").apply { writeBytes(frame(original)) }
        DurableFiles.decodeChunk(source, target, 1000, original.size.toLong(), 24) { false }
        val written = target.readBytes()
        assertEquals(1000 + original.size, written.size)
        assertTrue(written.copyOfRange(0, 1000).all { it == 7.toByte() })
        assertArrayEquals(original, written.copyOfRange(1000, written.size))
    }

    @Test
    fun frameCompletesWithOneByteInputReads() {
        val original = data(300_000)
        val sink = MemorySink(original.size)
        decode(frame(original), original.size.toLong(), sink, channel = SlowChannel(frame(original), 1))
        assertArrayEquals(original, sink.bytes)
    }

    @Test
    fun frameCompletesWithTinyBuffers() {
        val original = data(100_000)
        val sink = MemorySink(original.size)
        val tiny = ZstdChunkDecoder(24, inputBufferBytes = 3, outputBufferBytes = 7)
        val result = decode(frame(original), original.size.toLong(), sink, tiny)
        assertArrayEquals(original, sink.bytes)
        assertEquals(sha256(original), result.sha256)
    }

    @Test
    fun truncatedFrameIsRejected() {
        val original = data(500_000)
        val whole = frame(original)
        assertRejected("TRUNCATED_FRAME") {
            decode(whole.copyOf(whole.size / 2), original.size.toLong())
        }
    }

    @Test
    fun truncatedChecksumIsRejectedEvenAfterAllOutput() {
        val original = data(500_000)
        val whole = frame(original)
        val sink = MemorySink(original.size)
        assertRejected("TRUNCATED_FRAME") {
            decode(whole.copyOf(whole.size - 2), original.size.toLong(), sink)
        }
    }

    @Test
    fun incorrectChecksumIsRejected() {
        val original = data(500_000)
        val whole = frame(original)
        whole[whole.size - 1] = (whole[whole.size - 1].toInt() xor 0x01).toByte()
        assertRejected("CORRUPT_FRAME") { decode(whole, original.size.toLong()) }
    }

    @Test
    fun trailingBytesAreRejected() {
        val original = data(100_000)
        assertRejected("TRAILING_DATA") {
            decode(frame(original) + byteArrayOf(0, 1), original.size.toLong())
        }
    }

    @Test
    fun concatenatedFramesAreRejected() {
        val original = data(100_000)
        val sink = MemorySink(original.size * 2)
        assertRejected("TRAILING_DATA") {
            decode(frame(original) + frame(original), original.size.toLong(), sink)
        }
    }

    @Test
    fun additionalEmptyFrameIsRejected() {
        val original = data(100_000)
        val empty = frame(ByteArray(0))
        assertTrue(empty.isNotEmpty())
        assertRejected("TRAILING_DATA") { decode(frame(original) + empty, original.size.toLong()) }
    }

    @Test
    fun skippableFrameBeforeOrAfterIsRejected() {
        val original = data(100_000)
        val skip = skippableFrame(byteArrayOf(1, 2, 3, 4))
        assertRejected("TRAILING_DATA") { decode(frame(original) + skip, original.size.toLong()) }
        try {
            decode(skip + frame(original), original.size.toLong())
            fail("skippable leading frame accepted")
        } catch (error: ChunkDecodeException) {
            assertTrue(error.code, error.code == "TRAILING_DATA" || error.code == "OUTPUT_SIZE")
        }
    }

    @Test
    fun windowLargerThanTheLimitIsRejected() {
        val original = data(64 * 1024)
        assertRejected("CORRUPT_FRAME") { decode(windowFrame(original, 25), original.size.toLong()) }
        // Control: the same data at the allowed window decodes.
        val sink = MemorySink(original.size)
        decode(windowFrame(original, 24), original.size.toLong(), sink)
        assertArrayEquals(original, sink.bytes)
    }

    @Test
    fun windowLimitHoldsAfterContextReuse() {
        val original = data(64 * 1024)
        // Control: a context configured with libzstd's default limit (27)
        // accepts the window-25 frame, so the rejection below is the limit.
        ZstdChunkDecoder(27).use { decoder ->
            val sink = MemorySink(original.size)
            decode(windowFrame(original, 25), original.size.toLong(), sink, decoder)
            assertArrayEquals(original, sink.bytes)
        }
        ZstdChunkDecoder(24).use { decoder ->
            decode(frame(original), original.size.toLong(), decoder = decoder)
            assertRejected("CORRUPT_FRAME") {
                decode(windowFrame(original, 25), original.size.toLong(), decoder = decoder)
            }
            decode(frame(original), original.size.toLong(), decoder = decoder)
        }
    }

    @Test
    fun unexpectedDecodedSizeIsRejectedWithoutOverwriting() {
        val original = data(100_000)
        val sink = MemorySink(original.size)
        assertRejected("OUTPUT_TOO_LARGE") { decode(frame(original), original.size - 1L, sink) }
        assertTrue("nothing past the expected size", sink.bytes.size == original.size)
        assertRejected("OUTPUT_SIZE") { decode(frame(original), original.size + 1L) }
    }

    @Test
    fun partialChannelWritesAreCompleted() {
        val original = data(200_000)
        val sink = MemorySink(original.size, maxPerWrite = 3)
        val result = decode(frame(original), original.size.toLong(), sink)
        assertArrayEquals(original, sink.bytes)
        assertEquals(sha256(original), result.sha256)
        assertTrue(sink.calls > original.size / 3)
    }

    @Test
    fun sinkThatAcceptsNothingFails() {
        val original = data(10_000)
        assertRejected("WRITE_FAILED") {
            decode(frame(original), original.size.toLong(), PositionalSink { _, _ -> 0 })
        }
    }

    @Test
    fun cancellationIsObservedWhileDecoding() {
        val original = data(32 * 1024 * 1024)
        val compressed = frame(original)
        val cancel = AtomicBoolean(false)
        val started = java.util.concurrent.CountDownLatch(1)
        val slowSink = PositionalSink { buffer, _ ->
            started.countDown()
            Thread.sleep(20)
            val n = buffer.remaining()
            buffer.position(buffer.limit())
            n
        }
        var failure: ChunkDecodeException? = null
        val worker = Thread {
            try {
                decode(compressed, original.size.toLong(), slowSink, cancelled = { cancel.get() })
            } catch (error: ChunkDecodeException) {
                failure = error
            }
        }
        worker.start()
        assertTrue(started.await(5, java.util.concurrent.TimeUnit.SECONDS))
        assertTrue("decode should still be running", worker.isAlive)
        val asked = System.nanoTime()
        cancel.set(true)
        worker.join(5000)
        assertTrue(!worker.isAlive)
        assertEquals("CANCELLED", failure?.code)
        assertTrue((System.nanoTime() - asked) / 1_000_000 < 2000)
    }

    @Test
    fun sourceThatNeverDeliversIsDetected() {
        val stalled = object : ReadableByteChannel {
            override fun read(dst: ByteBuffer) = 0
            override fun isOpen() = true
            override fun close() {}
        }
        assertRejected("NO_PROGRESS") { decode(ByteArray(0), 10, channel = stalled) }
    }

    @Test
    fun decoderAndFilesAreReleasedAfterErrors() {
        val original = data(50_000)
        val bad = frame(original).also { it[it.size - 1] = (it[it.size - 1].toInt() xor 1).toByte() }
        val source = File(dir, "bad.zst").apply { writeBytes(bad) }
        val target = File(dir, "out")
        val fdDir = File("/proc/self/fd")
        assumeTrue("needs /proc/self/fd", fdDir.isDirectory)
        val before = fdDir.list()!!.size
        repeat(25) {
            assertRejected("CORRUPT_FRAME") {
                DurableFiles.decodeChunk(source, target, 0, original.size.toLong(), 24) { false }
            }
        }
        assertTrue("file descriptors leaked", fdDir.list()!!.size <= before + 2)
        // The same decoder recovers for the next valid chunk.
        ZstdChunkDecoder(24).use { decoder ->
            assertRejected("CORRUPT_FRAME") { decode(bad, original.size.toLong(), decoder = decoder) }
            decode(frame(original), original.size.toLong(), decoder = decoder)
        }
    }

    @Test
    fun bindingIsBuiltFromLibzstd160() {
        assertEquals("1.6.0", ZstdStreamDecompressor.libraryVersion())
    }

    @Test
    fun invalidBufferArgumentsNeverReachLibzstd() {
        ZstdStreamDecompressor().use { raw ->
            raw.reset(24)
            val src = ByteBuffer.allocateDirect(16)
            val dst = ByteBuffer.allocateDirect(16)
            val positions = IntArray(2)
            val ctxField = ZstdStreamDecompressor::class.java.getDeclaredField("ctx").apply { isAccessible = true }
            val ctx = ctxField.getLong(raw)
            for ((dstPos, dstLimit, srcPos, srcLimit) in listOf(
                listOf(0, 17, 0, 16),
                listOf(0, 16, 0, 17),
                listOf(-1, 16, 0, 16),
                listOf(0, 16, 5, 4),
            )) {
                val code = NativeZstd.decompress(ctx, dst, dstPos, dstLimit, src, srcPos, srcLimit, positions)
                assertEquals(-100000L, code)
            }
            assertEquals(-100000L, NativeZstd.decompress(ctx, dst, 0, 16, src, 0, 16, IntArray(1)))
        }
    }

    @Test
    fun decodesTheLastReferencePackageChunk() {
        val chunk = File(System.getProperty("user.home"), "Desktop/Gemma-Compression-Test/window-tuned/chunk64-wlog24/chunk-054.zst")
        assumeTrue("reference package not present", chunk.isFile)
        assertEquals(
            "43e3c4ffbee55ecf71ea52c773a01bdc51fd628a6c1b56400e620cf3a30d6628",
            DurableFiles.sha256(chunk, 0, chunk.length()) { false },
        )
        val target = File(dir, "model.installing")
        val result = DurableFiles.decodeChunk(chunk, target, 0, 35651584, 24) { false }
        assertEquals("1fc683089980a01846e2af06035badac673be824b9bc942f4352536a4d61c558", result.sha256)
        assertEquals(35651584L, target.length())
    }
}
