package io.edgemint.edgemint_worker

import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import java.io.File
import java.nio.file.Files
import java.security.MessageDigest

class DurableFilesTest {
    private lateinit var dir: File

    @Before
    fun setUp() {
        dir = Files.createTempDirectory("durable-files-test").toFile()
    }

    @After
    fun tearDown() {
        dir.deleteRecursively()
    }

    private fun hex(bytes: ByteArray) =
        ZstdChunkDecoder.hex(MessageDigest.getInstance("SHA-256").digest(bytes))

    @Test
    fun writeFileReplacesAtomicallyAndLeavesNoTemporaryFile() {
        val target = File(dir, "state/checkpoint.json")
        DurableFiles.writeFile(target, "first".toByteArray())
        DurableFiles.writeFile(target, "second".toByteArray())
        assertEquals("second", target.readText())
        assertEquals(listOf("checkpoint.json"), target.parentFile!!.list()!!.toList())
    }

    @Test
    fun renameMovesAcrossDirectoriesOnOneFilesystem() {
        val from = File(dir, "packages/model.installing").apply { parentFile!!.mkdirs(); writeText("model") }
        val to = File(dir, "app_flutter/model.litertlm")
        DurableFiles.rename(from, to)
        assertFalse(from.exists())
        assertEquals("model", to.readText())
    }

    @Test
    fun truncateOnlyShrinksAndCreatesMissingFiles() {
        val file = File(dir, "part").apply { writeBytes(ByteArray(100) { it.toByte() }) }
        DurableFiles.truncate(file, 40)
        assertEquals(40L, file.length())
        DurableFiles.truncate(file, 80)
        assertEquals(40L, file.length())
        val missing = File(dir, "missing")
        DurableFiles.truncate(missing, 0)
        assertTrue(missing.isFile)
    }

    @Test
    fun sha256OfARangeMatchesAndRejectsShortFiles() {
        val bytes = ByteArray(3 * 1024 * 1024 + 5) { (it * 31).toByte() }
        val file = File(dir, "blob").apply { writeBytes(bytes) }
        assertEquals(hex(bytes), DurableFiles.sha256(file, 0, bytes.size.toLong()) { false })
        assertEquals(
            hex(bytes.copyOfRange(1_000_000, 2_500_000)),
            DurableFiles.sha256(file, 1_000_000, 1_500_000) { false },
        )
        try {
            DurableFiles.sha256(file, 10, bytes.size.toLong()) { false }
            fail("range past the end accepted")
        } catch (error: ChunkDecodeException) {
            assertEquals("FILE_TOO_SHORT", error.code)
        }
        try {
            DurableFiles.sha256(file, 0, bytes.size.toLong()) { true }
            fail("cancellation ignored")
        } catch (error: ChunkDecodeException) {
            assertEquals("CANCELLED", error.code)
        }
        assertArrayEquals(bytes, file.readBytes())
    }
}
