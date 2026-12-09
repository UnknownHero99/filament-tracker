package dev.filamenttracker

import android.nfc.Tag
import android.nfc.tech.MifareClassic
import org.json.JSONObject
import java.io.IOException

class TagException(message: String) : Exception(message)

/** A MIFARE Classic 1K dump (64 blocks) to write to a magic tag. */
class TagJob(val name: String, val uid: String, val blocks: List<ByteArray>) {
    fun keyA(sector: Int): ByteArray = blocks[sector * 4 + 3].copyOfRange(0, 6)
    fun keyB(sector: Int): ByteArray = blocks[sector * 4 + 3].copyOfRange(10, 16)

    companion object {
        fun parse(json: String): TagJob {
            val o = JSONObject(json)
            val arr = o.getJSONArray("blocks")
            if (arr.length() != 64) throw TagException("Dump must have 64 blocks (MIFARE Classic 1K)")
            val blocks = (0 until 64).map { i ->
                if (arr.isNull(i)) throw TagException("Dump is incomplete (block $i unknown)")
                val b = hexToBytes(arr.getString(i))
                if (b.size != 16) throw TagException("Block $i is not 16 bytes")
                b
            }
            val b0 = blocks[0]
            val bcc = (b0[0].toInt() xor b0[1].toInt() xor b0[2].toInt() xor b0[3].toInt()) and 0xFF
            if (bcc != (b0[4].toInt() and 0xFF)) throw TagException("Block 0 has a wrong BCC, refusing to write")
            for (s in 0 until 16) {
                if (!accessBitsValid(blocks[s * 4 + 3])) throw TagException("Sector $s has invalid access bits, refusing to write")
            }
            return TagJob(o.optString("name"), o.optString("uid"), blocks)
        }

        private fun accessBitsValid(t: ByteArray): Boolean {
            val b6 = t[6].toInt() and 0xFF
            val b7 = t[7].toInt() and 0xFF
            val b8 = t[8].toInt() and 0xFF
            return (b7 shr 4) == (b6.inv() and 0x0F) &&
                (b8 and 0x0F) == ((b6.inv() shr 4) and 0x0F) &&
                (b8 shr 4) == (b7.inv() and 0x0F)
        }
    }
}

fun hexToBytes(s: String): ByteArray {
    val h = s.filter { !it.isWhitespace() }
    require(h.length % 2 == 0) { "odd hex length" }
    return ByteArray(h.length / 2) { i -> h.substring(i * 2, i * 2 + 2).toInt(16).toByte() }
}

fun ByteArray.toHex(): String = joinToString("") { "%02X".format(it) }

/**
 * Writes Bambu dumps to Gen2 / CUID ("direct write") magic tags.
 *
 * Bambu's sector trailers make every sector read-only once written, so the order matters:
 * block 0 (the UID) is written first. If the tag isn't a magic tag, that write fails before
 * anything else on the tag has been changed.
 */
object TagWriter {
    private val DEFAULT_KEY = ByteArray(6) { 0xFF.toByte() }

    private enum class Auth { DEFAULT, DUMP, NONE }

    fun mifareOf(tag: Tag): MifareClassic =
        MifareClassic.get(tag)
            ?: throw TagException("Not a MIFARE Classic tag, or this phone's NFC chip can't read MIFARE Classic.")

    fun write(tag: Tag, job: TagJob, progress: (step: Int, total: Int, message: String) -> Unit) {
        val mfc = mifareOf(tag)
        try {
            mfc.connect()
            if (mfc.size != MifareClassic.SIZE_1K) {
                throw TagException("This is not a MIFARE Classic 1K tag (${mfc.size} bytes).")
            }
            for (sector in 0 until 16) {
                progress(sector, 16, "Writing sector ${sector + 1} of 16…")
                when (authenticate(mfc, sector, job)) {
                    Auth.DEFAULT -> writeSector(mfc, sector, job)
                    Auth.DUMP -> {
                        // Already written by an earlier (interrupted) attempt: just check it.
                        if (!sectorMatches(mfc, sector, job)) {
                            throw TagException("Sector $sector is already locked with different data. This tag can't be reused.")
                        }
                    }
                    Auth.NONE -> throw TagException(
                        if (sector == 0) "This tag isn't blank (sector 0 uses unknown keys). Use a new Gen2/CUID magic tag."
                        else "Sector $sector uses unknown keys. Use a new Gen2/CUID magic tag."
                    )
                }
            }
            progress(16, 16, "Done")
        } catch (e: TagException) {
            throw e
        } catch (e: IOException) {
            throw TagException("Lost the tag (${e.message ?: "I/O error"}). Hold it still against the phone and try again.")
        } finally {
            try { mfc.close() } catch (_: IOException) {}
        }
    }

    private fun writeSector(mfc: MifareClassic, sector: Int, job: TagJob) {
        val first = mfc.sectorToBlock(sector)
        if (sector == 0) {
            val current = mfc.readBlock(0)
            if (!current.contentEquals(job.blocks[0])) {
                try {
                    mfc.writeBlock(0, job.blocks[0])
                } catch (e: IOException) {
                    throw TagException(
                        "This tag doesn't allow changing its UID (block 0). You need a Gen2 / CUID magic tag. " +
                            "Gen1a tags can't be written from Android. Nothing was written."
                    )
                }
            }
            mfc.writeBlock(1, job.blocks[1])
            mfc.writeBlock(2, job.blocks[2])
        } else {
            for (b in first until first + 3) mfc.writeBlock(b, job.blocks[b])
        }
        mfc.writeBlock(first + 3, job.blocks[first + 3]) // trailer last: locks the sector
    }

    private fun tryAuth(mfc: MifareClassic, sector: Int, key: ByteArray, useB: Boolean): Boolean {
        val ok = try {
            if (useB) mfc.authenticateSectorWithKeyB(sector, key) else mfc.authenticateSectorWithKeyA(sector, key)
        } catch (e: IOException) {
            false
        }
        if (!ok) {
            // A failed authentication halts the card; reconnect before the next attempt.
            try {
                mfc.close()
                mfc.connect()
            } catch (e: IOException) {
                throw TagException("Lost the tag. Hold it still against the phone and try again.")
            }
        }
        return ok
    }

    private fun authenticate(mfc: MifareClassic, sector: Int, job: TagJob): Auth = when {
        tryAuth(mfc, sector, DEFAULT_KEY, useB = false) -> Auth.DEFAULT
        tryAuth(mfc, sector, DEFAULT_KEY, useB = true) -> Auth.DEFAULT
        tryAuth(mfc, sector, job.keyA(sector), useB = false) -> Auth.DUMP
        tryAuth(mfc, sector, job.keyB(sector), useB = true) -> Auth.DUMP
        else -> Auth.NONE
    }

    private fun sectorMatches(mfc: MifareClassic, sector: Int, job: TagJob): Boolean {
        val first = mfc.sectorToBlock(sector)
        for (b in first until first + 3) {
            if (!mfc.readBlock(b).contentEquals(job.blocks[b])) return false
        }
        // Keys read back as zeros; compare the access bits only.
        val t = mfc.readBlock(first + 3)
        return t.copyOfRange(6, 9).contentEquals(job.blocks[first + 3].copyOfRange(6, 9))
    }

    /** Re-reads the tag with the dump's keys. Returns a list of problems (empty = identical). */
    fun verify(tag: Tag, job: TagJob): List<String> {
        val mfc = mifareOf(tag)
        val problems = mutableListOf<String>()
        try {
            mfc.connect()
            val uid = tag.id.toHex()
            if (!job.blocks[0].toHex().startsWith(uid)) problems.add("UID is $uid, expected ${job.blocks[0].copyOfRange(0, 4).toHex()}")
            for (sector in 0 until 16) {
                val ok = tryAuth(mfc, sector, job.keyA(sector), useB = false) ||
                    tryAuth(mfc, sector, job.keyB(sector), useB = true)
                if (!ok) {
                    problems.add("sector $sector: the dump's keys don't work")
                    continue
                }
                if (!sectorMatches(mfc, sector, job)) problems.add("sector $sector: data differs")
            }
        } catch (e: TagException) {
            throw e
        } catch (e: IOException) {
            throw TagException("Lost the tag while verifying. Hold it still and try again.")
        } finally {
            try { mfc.close() } catch (_: IOException) {}
        }
        return problems
    }
}
