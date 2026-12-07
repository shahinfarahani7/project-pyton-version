package io.edgemint.edgemint_worker

import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.nio.Buffer
import java.nio.ByteBuffer
import java.nio.channels.FileChannel
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.nio.file.StandardOpenOption
import java.security.MessageDigest

/** File operations whose result survives a crash or power loss once they return. */
object DurableFiles {
    /** Writes [bytes] to [target] through a synced temporary file and an atomic rename. */
    fun writeFile(target: File, bytes: ByteArray) {
        val parent = target.absoluteFile.parentFile ?: throw IOException("No parent for $target")
        parent.mkdirs()
        val temp = File(parent, "${target.name}.tmp-${System.nanoTime()}")
        try {
            FileOutputStream(temp).use { out ->
                out.write(bytes)
                out.flush()
                out.fd.sync()
            }
            Files.move(temp.toPath(), target.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
            syncDirectory(parent)
        } finally {
            if (temp.exists()) temp.delete()
        }
    }

    /** Atomic same-filesystem rename, then sync of both parent directories. */
    fun rename(from: File, to: File) {
        val toParent = to.absoluteFile.parentFile ?: throw IOException("No parent for $to")
        toParent.mkdirs()
        Files.move(from.toPath(), to.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
        syncDirectory(toParent)
        val fromParent = from.absoluteFile.parentFile
        if (fromParent != null && fromParent != toParent) syncDirectory(fromParent)
    }

    fun syncFile(file: File) {
        FileChannel.open(file.toPath(), StandardOpenOption.WRITE).use { it.force(true) }
    }

    fun syncDirectory(directory: File) {
        try {
            FileChannel.open(directory.toPath(), StandardOpenOption.READ).use { it.force(true) }
        } catch (error: IOException) {
            val fd = android.system.Os.open(directory.path, android.system.OsConstants.O_RDONLY, 0)
            try {
                android.system.Os.fsync(fd)
            } finally {
                android.system.Os.close(fd)
            }
        }
    }

    /** Shrinks or creates [file] at [length] bytes and syncs it. */
    fun truncate(file: File, length: Long) {
        require(length >= 0)
        FileChannel.open(file.toPath(), StandardOpenOption.CREATE, StandardOpenOption.WRITE).use { channel ->
            if (channel.size() > length) channel.truncate(length)
            channel.force(true)
        }
    }

    /** SHA-256 of [length] bytes starting at [offset], read in fixed blocks. */
    fun sha256(file: File, offset: Long, length: Long, isCancelled: () -> Boolean): String {
        require(offset >= 0 && length >= 0)
        val digest = MessageDigest.getInstance("SHA-256")
        val buffer = ByteBuffer.allocateDirect(1024 * 1024)
        val view: Buffer = buffer
        FileChannel.open(file.toPath(), StandardOpenOption.READ).use { channel ->
            if (channel.size() < offset + length) {
                throw ChunkDecodeException("FILE_TOO_SHORT", "${file.name} is shorter than the requested range")
            }
            var position = offset
            val end = offset + length
            while (position < end) {
                if (isCancelled()) throw ChunkDecodeException("CANCELLED", "Hashing was cancelled")
                view.clear()
                val want = minOf(buffer.capacity().toLong(), end - position).toInt()
                view.limit(want)
                val n = channel.read(buffer, position)
                if (n <= 0) throw ChunkDecodeException("FILE_TOO_SHORT", "${file.name} ended early")
                view.flip()
                digest.update(buffer)
                position += n
            }
        }
        return ZstdChunkDecoder.hex(digest.digest())
    }

    /** Decodes one zstd frame file into [target] at [offset], then syncs [target]. */
    fun decodeChunk(
        source: File,
        target: File,
        offset: Long,
        expectedSize: Long,
        windowLogMax: Int,
        isCancelled: () -> Boolean,
    ): ChunkDecodeResult {
        ZstdChunkDecoder(windowLogMax).use { decoder ->
            FileChannel.open(source.toPath(), StandardOpenOption.READ).use { input ->
                FileChannel.open(target.toPath(), StandardOpenOption.CREATE, StandardOpenOption.WRITE).use { output ->
                    val result = decoder.decode(
                        input,
                        PositionalSink { buffer, position -> output.write(buffer, position) },
                        offset,
                        expectedSize,
                        isCancelled,
                    )
                    output.force(true)
                    return result
                }
            }
        }
    }
}
