package dev.filamenttracker

import android.nfc.Tag
import android.nfc.tech.MifareClassic
import org.json.JSONObject
import java.io.IOException

class TagException(message: String) : Exception(message)

/** A MIFARE Classic 1K dump (64 blocks) to write to a magic tag. */
class TagJob(val name: String, val uid: String, val blocks: List<ByteArray>) {
    /** Old keys of a reused tag, kept so a retry after an interrupted write can still unlock it. */
    var unlockKeys: List<Pair<ByteArray, ByteArray>>? = null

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
 * Block 0 (the UID) is written first: if the tag isn't a magic tag, that write fails before the rest
 * of the tag has been changed.
 *
 * Reusing tags: Bambu's trailers (access bits 87 87 87) make data blocks and keys read-only, but
 * still let key B rewrite the access bits. So a tag written earlier is unlocked per sector with its
 * old key B: first the access bits are opened up (7F 07 88: key B may write the keys), then the
 * trailer is reset to factory keys and access bits. The old keys come from the server, which only
 * hands them out for tags this app wrote.
 */
object TagWriter {
    private val DEFAULT_KEY = ByteArray(6) { 0xFF.toByte() }
    private val UNLOCK_ACCESS = hexToBytes("7F078869")
    private val FACTORY_TRAILER = hexToBytes("FFFFFFFFFFFF" + "FF078069" + "FFFFFFFFFFFF")

    private enum class Auth { DEFAULT, DUMP, NONE }

    fun mifareOf(tag: Tag): MifareClassic =
        MifareClassic.get(tag)
            ?: throw TagException("Not a MIFARE Classic tag, or this phone's NFC chip can't read MIFARE Classic.")

    fun write(
        tag: Tag,
        job: TagJob,
        oldKeys: (uid: String) -> List<Pair<ByteArray, ByteArray>>?,
        progress: (step: Int, total: Int, message: String) -> Unit,
    ) {
        val mfc = mifareOf(tag)
        try {
            mfc.connect()
            if (mfc.size != MifareClassic.SIZE_1K) {
                throw TagException("This is not a MIFARE Classic 1K tag (${mfc.size} bytes).")
            }
            for (sector in 0 until 16) {
                progress(sector, 16, "Writing sector ${sector + 1} of 16…")
                var auth = authenticate(mfc, sector, job)
                var originalTrailer: ByteArray? = null
                if (auth == Auth.NONE) {
                    val keys = job.unlockKeys ?: oldKeys(tag.id.toHex())?.also { job.unlockKeys = it }
                    if (keys != null) {
                        progress(sector, 16, "Unlocking sector ${sector + 1} of 16 for reuse…")
                        originalTrailer = unlockSector(mfc, sector, keys[sector].first, keys[sector].second)
                        auth = authenticate(mfc, sector, job)
                    }
                }
                when (auth) {
                    Auth.DEFAULT -> try {
                        writeSector(mfc, sector, job)
                    } catch (e: TagException) {
                        // Block 0 refused (not a magic tag): lock sector 0 again as it was before.
                        if (sector == 0 && originalTrailer != null) restoreTrailer(mfc, originalTrailer)
                        throw e
                    }
                    Auth.DUMP -> {
                        // Already written by an earlier (interrupted) attempt: keep it if it matches,
                        // otherwise unlock it with these keys and write it again.
                        if (!sectorMatches(mfc, sector, job)) {
                            unlockSector(mfc, sector, job.keyA(sector), job.keyB(sector))
                            if (authenticate(mfc, sector, job) != Auth.DEFAULT) {
                                throw TagException("Sector $sector couldn't be unlocked.")
                            }
                            writeSector(mfc, sector, job)
                        }
                    }
                    Auth.NONE -> throw TagException(
                        if (job.unlockKeys == null) {
                            "This tag isn't blank and wasn't written by Filament Tracker, so its keys are unknown. " +
                                "Use a blank Gen2/CUID tag, or one this app wrote before."
                        } else {
                            "Sector $sector couldn't be unlocked with the tag's old keys."
                        }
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

    /** Turns a sector locked with Bambu's access bits back into a factory-blank one.
     *  Returns the original trailer (keys + access bits) so it can be put back if needed. */
    private fun unlockSector(mfc: MifareClassic, sector: Int, keyA: ByteArray, keyB: ByteArray): ByteArray {
        val trailer = mfc.sectorToBlock(sector) + 3
        if (!tryAuth(mfc, sector, keyB, useB = true)) {
            throw TagException("Sector $sector: the tag's old key B doesn't work, so it can't be unlocked.")
        }
        val original = try {
            keyA + mfc.readBlock(trailer).copyOfRange(6, 10) + keyB // keys read back as zeros
        } catch (e: IOException) {
            throw TagException("Sector $sector: couldn't read its access bits (${e.message ?: "I/O error"}).")
        }
        try {
            // Step 1: only the access bits are writable - open them so key B may change the keys.
            mfc.writeBlock(trailer, keyA + UNLOCK_ACCESS + keyB)
            if (!tryAuth(mfc, sector, keyB, useB = true)) {
                throw TagException("Sector $sector: lost access while unlocking. Tap the tag again to retry.")
            }
            // Step 2: back to factory keys and access bits.
            mfc.writeBlock(trailer, FACTORY_TRAILER)
        } catch (e: IOException) {
            throw TagException("Sector $sector refused to unlock (${e.message ?: "I/O error"}). This tag may not support being reused.")
        }
        return original
    }

    private fun restoreTrailer(mfc: MifareClassic, original: ByteArray) {
        try {
            if (tryAuth(mfc, 0, DEFAULT_KEY, useB = false)) mfc.writeBlock(3, original)
        } catch (_: Exception) {
            // best effort; the error about block 0 is what the user needs to see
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
