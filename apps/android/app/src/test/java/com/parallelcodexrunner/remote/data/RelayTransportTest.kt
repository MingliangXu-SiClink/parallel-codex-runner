package com.parallelcodexrunner.remote.data

import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.addJsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RelayTransportTest {
    @Test
    fun defaultRelayClientDetectsStaleWebSockets() {
        val client = defaultRelayHttpClient()

        assertEquals(20_000, client.pingIntervalMillis)
        assertEquals(15_000, client.connectTimeoutMillis)
        assertEquals(15_000, client.writeTimeoutMillis)
    }

    @Test
    fun malformedSequenceStillRetainsMessageIdForAcknowledgement() {
        val delivery = relayDelivery(buildJsonObject {
            put("message_id", "message-1")
            put("sender_device_id", "mac-1")
            put("target_device_id", "android-1")
            put("sequence", "not-a-number")
            put("ciphertext", "ciphertext")
        })

        assertEquals("message-1", delivery?.messageId)
        assertNull(delivery?.sequence)
    }

    @Test
    fun invalidNestedFieldsDoNotPreventDeliveryAcknowledgementMetadata() {
        val delivery = relayDelivery(buildJsonObject {
            put("message_id", "message-2")
            put("sender_device_id", buildJsonObject { put("invalid", true) })
            put("sequence", 12)
        })

        assertEquals("message-2", delivery?.messageId)
        assertNull(delivery?.sender)
        assertEquals(12L, delivery?.sequence)
    }

    @Test
    fun frameWithoutMessageIdCannotBeAcknowledged() {
        assertNull(relayDelivery(buildJsonObject { put("sequence", 1) }))
    }

    @Test
    fun parsesEventBatchWithEventsAndExplicitRevision() {
        val batch = parsePushEventBatch(
            senderDeviceId = "mac-1",
            plain = buildJsonObject {
                put("type", "event_batch")
                put("revision", 42L)
                putJsonArray("events") {
                    addJsonObject {
                        put("revision", 41L)
                        put("kind", "run.updated")
                        put("workspace_id", "ws-1")
                        put("run_id", "run-1")
                    }
                    addJsonObject {
                        put("revision", 42L)
                        put("kind", "followup.updated")
                        put("workspace_id", "ws-1")
                    }
                }
            },
        )

        assertNotNull(batch)
        assertEquals("mac-1", batch!!.senderDeviceId)
        assertEquals(42L, batch.revision)
        assertFalse(batch.resyncRequired)
        assertEquals(2, batch.events.size)
        assertEquals("run.updated", batch.events[0].kind)
        assertEquals("run-1", batch.events[0].runId)
    }

    @Test
    fun eventBatchHandlesNullEventsWhenResyncIsRequired() {
        val batch = parsePushEventBatch(
            senderDeviceId = "mac-1",
            plain = buildJsonObject {
                put("type", "event_batch")
                put("revision", 99L)
                put("resync_required", true)
                put("events", JsonNull)
            },
        )

        assertNotNull(batch)
        assertTrue(batch!!.resyncRequired)
        assertEquals(99L, batch.revision)
        assertTrue(batch.events.isEmpty())
    }

    @Test
    fun eventBatchFallsBackToLastEventRevisionAndIgnoresEmptyOrResponseFrames() {
        val fallback = parsePushEventBatch(
            senderDeviceId = "mac-1",
            plain = buildJsonObject {
                put("type", "event_batch")
                putJsonArray("events") {
                    addJsonObject {
                        put("revision", 7L)
                        put("kind", "workspace.updated")
                    }
                }
            },
        )
        assertEquals(7L, fallback?.revision)

        assertNull(parsePushEventBatch("mac-1", buildJsonObject {
            put("type", "event_batch")
            putJsonArray("events") {}
        }))
        assertNull(parsePushEventBatch("mac-1", buildJsonObject {
            put("type", "response")
        }))
    }
}
