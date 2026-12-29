package com.parallelcodexrunner.remote.data

import android.content.Context
import android.content.ContextWrapper
import android.content.SharedPreferences
import androidx.test.platform.app.InstrumentationRegistry
import java.util.UUID
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class SecureStoreCommitTest {
    private val data = "pcr_remote_secure"
    private val backup = "pcr_remote_secure_recovery"
    private val prefix = "commit-test-" + UUID.randomUUID() + "-"
    private val app = InstrumentationRegistry.getInstrumentation().targetContext
    private var rejectWritesTo: String? = null

    private fun prefs(name: String) = app.getSharedPreferences(prefix + name, Context.MODE_PRIVATE)

    private val isolated = object : ContextWrapper(app) {
        override fun getSharedPreferences(name: String, mode: Int): SharedPreferences {
            val file = prefs(name)
            return object : SharedPreferences by file {
                override fun edit(): SharedPreferences.Editor {
                    val editor = file.edit()
                    return object : SharedPreferences.Editor by editor {
                        override fun commit(): Boolean = rejectWritesTo != name && editor.commit()
                    }
                }
            }
        }
    }

    @After
    fun removeTestFiles() {
        app.deleteSharedPreferences(prefix + data)
        app.deleteSharedPreferences(prefix + backup)
    }

    @Test
    fun failedWritesDoNotPublishNewCredentialsOrRemoveThePreviousPairing() {
        val store = SecureStore(isolated)
        store.putStrings(mapOf("relay_tokens" to "old", "relay_url" to "previous"))
        rejectWritesTo = data
        assertThrows(IllegalStateException::class.java) { store.putString("relay_tokens", "new") }
        assertThrows(IllegalStateException::class.java) { store.remove("relay_tokens") }
        assertThrows(IllegalStateException::class.java) {
            store.putStrings(mapOf("relay_tokens" to "new"), removeKeys = setOf("relay_url"))
        }
        assertEquals("old", store.getString("relay_tokens"))
        assertEquals("previous", SecureStore(isolated).getString("relay_url"))
        rejectWritesTo = null
        store.putStrings(mapOf("relay_tokens" to "new"), removeKeys = setOf("relay_url"))
        assertNull(store.getString("relay_url"))
        assertEquals("new", SecureStore(isolated).getString("relay_tokens"))
    }

    @Test
    fun recoveryPreservesTheOriginalUntilBothBackupAndCleanupCanCommit() {
        val store = SecureStore(isolated)
        store.putString("relay_url", "unchanged")
        check(prefs(data).edit().putString("test_broken_entry", "unreadable").commit())
        rejectWritesTo = backup
        assertThrows(IllegalStateException::class.java) { store.prepare() }
        assertTrue(prefs(backup).all.isEmpty())
        assertTrue(prefs(data).contains("test_broken_entry"))

        rejectWritesTo = data
        assertThrows(IllegalStateException::class.java) { store.prepare() }
        assertTrue(prefs(backup).all.containsValue("unreadable"))
        assertTrue(prefs(data).contains("test_broken_entry"))

        rejectWritesTo = null
        assertEquals(SecureStoreRecoveryReport(false, 1), store.prepare())
        assertFalse(prefs(data).contains("test_broken_entry"))
        assertEquals("unchanged", SecureStore(isolated).getString("relay_url"))
        assertNull(store.prepare())
    }
}
