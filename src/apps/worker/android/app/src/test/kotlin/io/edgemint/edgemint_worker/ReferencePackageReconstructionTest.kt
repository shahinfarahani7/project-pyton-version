package io.edgemint.edgemint_worker

import org.junit.Assert.assertEquals
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

/**
 * Rebuilds the full 55-chunk reference package with the app's decoder and
 * checks every chunk and the final model SHA-256. Host only and opt-in
 * (`EDGEMINT_FULL_PACKAGE=1`): it writes 3.66 GB. Not device evidence.
 */
class ReferencePackageReconstructionTest {
    @Test
    fun reconstructsTheReferenceModelExactly() {
        assumeTrue("set EDGEMINT_FULL_PACKAGE=1 to run", System.getenv("EDGEMINT_FULL_PACKAGE") == "1")
        val hostLibrary = System.getProperty("edgemint.zstd.hostLibrary")
        assumeTrue(hostLibrary != null && File(hostLibrary).isFile)
        val dir = File(System.getProperty("user.home"), "Desktop/Gemma-Compression-Test/window-tuned/chunk64-wlog24")
        val manifest = File(dir, "manifest.json")
        assumeTrue("reference package not present", manifest.isFile)
        val text = manifest.readText()
        val chunk = Regex(
            "\"file\": \"(chunk-\\d{3}\\.zst)\",\\s*\"offset\": (\\d+),\\s*\"compressedSize\": (\\d+),\\s*" +
                "\"uncompressedSize\": (\\d+),\\s*\"compressedSha256\": \"([0-9a-f]{64})\",\\s*" +
                "\"uncompressedSha256\": \"([0-9a-f]{64})\"",
        )
        val chunks = chunk.findAll(text).toList()
        assertEquals(55, chunks.size)
        val workDir = Files.createTempDirectory("reference-reconstruction").toFile()
        val target = File(workDir, "model.installing")
        try {
            var decodeNanos = 0L
            var hashNanos = 0L
            for (match in chunks) {
                val (file, offset, compressedSize, size, compressedSha, sha) = match.destructured
                val source = File(dir, file)
                assertEquals(compressedSize.toLong(), source.length())
                var started = System.nanoTime()
                assertEquals(compressedSha, DurableFiles.sha256(source, 0, source.length()) { false })
                hashNanos += System.nanoTime() - started
                started = System.nanoTime()
                val result = DurableFiles.decodeChunk(source, target, offset.toLong(), size.toLong(), 24) { false }
                decodeNanos += System.nanoTime() - started
                assertEquals(file, sha, result.sha256)
            }
            assertEquals(3659530240L, target.length())
            val started = System.nanoTime()
            assertEquals(
                "0b2a8980ce155fd97673d8e820b4d29d9c7d99b8fa6806f425d969b145bd52e0",
                DurableFiles.sha256(target, 0, target.length()) { false },
            )
            val finalNanos = System.nanoTime() - started
            val peakRss = File("/proc/self/status").readLines().firstOrNull { it.startsWith("VmHWM") }
            println(
                "REFERENCE RECONSTRUCTION host: decode+sync ${decodeNanos / 1_000_000} ms, " +
                    "compressed sha ${hashNanos / 1_000_000} ms, final sha ${finalNanos / 1_000_000} ms, " +
                    "JVM process $peakRss",
            )
        } finally {
            workDir.deleteRecursively()
        }
    }
}
