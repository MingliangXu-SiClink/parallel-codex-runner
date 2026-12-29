package com.parallelcodexrunner.remote.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test

class ConversationViewportStoreTest {
    @Test
    fun viewportScaleIncludesTheAndroidSystemFontScale() {
        assertEquals(
            1.3225f,
            conversationViewportTextScale(
                appTextScale = 1.15f,
                systemFontScale = 1.15f,
            ),
            0.0001f,
        )
        assertEquals(
            1f,
            conversationViewportTextScale(
                appTextScale = 0f,
                systemFontScale = -1f,
            ),
            0f,
        )
    }

    @Test
    fun viewportWidthChangesOnlyWhenBothLayoutsAreKnownAndDifferent() {
        assertEquals(false, conversationViewportWidthChanged(null, 360))
        assertEquals(false, conversationViewportWidthChanged(0, 360))
        assertEquals(false, conversationViewportWidthChanged(360, 360))
        assertEquals(true, conversationViewportWidthChanged(360, 411))
    }

    @Test
    fun viewportIdentityIncludesSelectedAgent() {
        val first = conversationViewportKey("mac", "workspace", "run", 1)
        val second = conversationViewportKey("mac", "workspace", "run", 2)

        assertNotEquals(first, second)
        assertEquals(first, conversationViewportKey("mac", "workspace", "run", 1))
    }

    @Test
    fun aNewOrBottomFollowingAgentStartsAtTheTailBeforeItsFirstFrame() {
        val blocks = listOf(block("prompt"), block("agent-switch"), block("answer"))

        assertEquals(
            ConversationViewportPosition(index = blocks.size, offset = 0),
            initialConversationViewportPosition(null, blocks),
        )
        assertEquals(
            ConversationViewportPosition(index = blocks.size, offset = 0),
            initialConversationViewportPosition(
                ConversationViewportRecord(
                    anchorBlockId = "prompt",
                    anchorSignature = null,
                    anchorIndex = 0,
                    anchorOffset = 0,
                    followLatest = true,
                ),
                blocks,
            ),
        )
    }

    @Test
    fun aSavedAgentStartsAtItsResolvedAnchorWithoutASecondFrameJump() {
        val blocks = listOf(block("older"), block("answer"), block("newer"))
        val record = ConversationViewportRecord(
            anchorBlockId = "answer",
            anchorSignature = null,
            anchorIndex = 0,
            anchorOffset = 137,
            followLatest = false,
        )

        assertEquals(
            ConversationViewportPosition(index = 1, offset = 137),
            initialConversationViewportPosition(record, blocks),
        )
    }

    @Test
    fun rescalesTheSavedOffsetWhenTextSizeChanges() {
        val record = ConversationViewportRecord(
            anchorBlockId = "answer",
            anchorSignature = null,
            anchorIndex = 1,
            anchorOffset = 800,
            followLatest = false,
            anchorItemSize = 1_000,
            anchorViewportSize = 400,
            textScale = 1f,
        )

        assertEquals(920, rescaledConversationOffset(record, currentTextScale = 1.15f))
        assertEquals(
            1_200,
            rescaledConversationOffset(
                record,
                currentTextScale = 1.15f,
                currentItemSize = 1_500,
            ),
        )
        assertEquals(
            1_300,
            rescaledConversationOffset(
                record,
                currentTextScale = 1.15f,
                currentItemSize = 1_500,
                currentViewportSize = 400,
            ),
        )
    }

    @Test
    fun initialRestoreUsesTheCurrentTextScaleBeforeTheFirstFrame() {
        val blocks = listOf(block("older"), block("answer"), block("newer"))
        val record = ConversationViewportRecord(
            anchorBlockId = "answer",
            anchorSignature = null,
            anchorIndex = 1,
            anchorOffset = 200,
            followLatest = false,
            textScale = 1f,
        )

        assertEquals(
            ConversationViewportPosition(index = 1, offset = 230),
            initialConversationViewportPosition(record, blocks, textScale = 1.15f),
        )
    }

    @Test
    fun textLayoutResolvesTheLineContainingAViewportAnchor() {
        val layout = ConversationTextLayout(
            textSizePx = 42f,
            lineStarts = intArrayOf(0, 12, 28, 45),
            lineTops = intArrayOf(0, 40, 80, 120),
            lineBottoms = intArrayOf(40, 80, 120, 160),
        )

        assertEquals(12, layout.characterOffsetAtY(67))
        assertEquals(80, layout.yForCharacterOffset(31))
        assertEquals(
            true,
            layout.hasSameGeometry(
                ConversationTextLayout(
                    textSizePx = 42f,
                    lineStarts = intArrayOf(0, 12, 28, 45),
                    lineTops = intArrayOf(0, 40, 80, 120),
                    lineBottoms = intArrayOf(40, 80, 120, 160),
                )
            ),
        )
    }

    @Test
    fun semanticRestoreKeepsTheSameTextAtTheViewportFocus() {
        val record = ConversationViewportRecord(
            anchorBlockId = "answer",
            anchorSignature = null,
            anchorIndex = 1,
            anchorOffset = 600,
            followLatest = false,
            anchorViewportSize = 400,
            anchorTextOffset = 28,
            anchorTextSizePx = 42f,
            anchorTextViewportFraction = 0.5f,
        )
        val resizedLayout = ConversationTextLayout(
            textSizePx = 48.3f,
            lineStarts = intArrayOf(0, 12, 28, 45),
            lineTops = intArrayOf(0, 60, 140, 220),
            lineBottoms = intArrayOf(60, 140, 220, 300),
        )

        assertEquals(
            40,
            restoredConversationTextOffset(
                record = record,
                layout = resizedLayout,
                currentItemSize = 1_000,
                currentViewportSize = 200,
            ),
        )
    }

    @Test
    fun restoresTheSameBlockAfterOlderHistoryIsPrepended() {
        val record = ConversationViewportRecord(
            anchorBlockId = "answer-2",
            anchorSignature = null,
            anchorIndex = 1,
            anchorOffset = 184,
            followLatest = false,
        )
        val blocks = listOf(
            block("older-1"),
            block("older-2"),
            block("answer-1"),
            block("answer-2"),
        )

        assertEquals(3, restoredConversationIndex(record, blocks))
    }

    @Test
    fun capturesTheExactVisibleBlockAndPixelOffset() {
        val blocks = listOf(block("answer-1", "first body"), block("answer-2", "second body"))
        val record = conversationViewportRecord(
            firstVisibleItemIndex = 1,
            firstVisibleItemScrollOffset = 237,
            followLatest = false,
            blocks = blocks,
        )
        val sameBlockDifferentOffset = conversationViewportRecord(
            firstVisibleItemIndex = 1,
            firstVisibleItemScrollOffset = 0,
            followLatest = false,
            blocks = blocks,
        )
        val otherBlock = conversationViewportRecord(
            firstVisibleItemIndex = 0,
            firstVisibleItemScrollOffset = 237,
            followLatest = false,
            blocks = blocks,
        )

        assertEquals("answer-2", record.anchorBlockId)
        assertEquals(1, record.anchorIndex)
        assertEquals(237, record.anchorOffset)
        assertEquals(false, record.followLatest)
        org.junit.Assert.assertNotNull(record.anchorSignature)
        assertEquals(sameBlockDifferentOffset.anchorSignature, record.anchorSignature)
        org.junit.Assert.assertNotEquals(otherBlock.anchorSignature, record.anchorSignature)
    }

    @Test
    fun restoresByContentWhenARebuiltHistoryChangesBlockIds() {
        val oldBlocks = listOf(block("history-4", "same answer"))
        val record = conversationViewportRecord(
            firstVisibleItemIndex = 0,
            firstVisibleItemScrollOffset = 91,
            followLatest = false,
            blocks = oldBlocks,
        )
        val rebuiltBlocks = listOf(
            block("history-0", "older answer"),
            block("history-5", "same answer"),
        )

        assertEquals(1, restoredConversationIndex(record, rebuiltBlocks))
    }

    @Test
    fun signatureLookupStopsAtTheFirstClosestMatch() {
        val old = conversationViewportRecord(0, 91, false, listOf(block("prior", "same answer")))
            .copy(anchorBlockId = null, anchorIndex = 2048)
        val visited = mutableListOf<Int>()
        val blocks = object : AbstractList<MobileTranscriptBlock>() {
            override val size = 4096
            override fun get(index: Int): MobileTranscriptBlock {
                visited += index
                return block("rebuilt-$index", if (index == 2050) "same answer" else "other")
            }
        }

        assertEquals(ConversationViewportPosition(2050, 91), initialConversationViewportPosition(old, blocks))
        assertEquals(listOf(2048, 2047, 2049, 2046, 2050), visited)
    }

    @Test
    fun aMissingAnchorDefersRestorationWhileHistoryLoads() {
        val saved = conversationViewportRecord(0, 91, false, listOf(block("older")))
        assertEquals(
            ConversationViewportPosition(index = 0, offset = 91, anchorMissing = true),
            initialConversationViewportPosition(saved, listOf(block("newest"))),
        )
        assertEquals(
            ConversationViewportPosition(index = 0, offset = 91),
            initialConversationViewportPosition(saved, listOf(block("older"), block("newest"))),
        )
    }

    @Test
    fun rebuiltLongHistoriesPreferTheNearestMatchingPassage() {
        val old = conversationViewportRecord(0, 91, false, listOf(block("prior", "same answer")))
            .copy(anchorIndex = 2048)
        // Existing installations persist these lowercase UTF-8 SHA-256 signatures.
        assertEquals(
            "d1b97b2cd568bd9c818f7ae231f9336a776da86802f9e8cc14b9a4cd245abfc9",
            old.anchorSignature,
        )
        val repeats = setOf(1, 2041, 2055, 2059)
        val history = List(4096) { i ->
            block("rebuilt-$i", if (i in repeats) "same answer" else "other answer $i")
        }

        assertEquals(2041, restoredConversationIndex(old, history))
        assertEquals(2055, restoredConversationIndex(old.copy(anchorIndex = 2056), history))
        assertEquals(2059, restoredConversationIndex(old.copy(anchorIndex = Int.MAX_VALUE), history))
        assertEquals(1, restoredConversationIndex(old.copy(anchorIndex = -1), history))
        assertEquals(0, restoredConversationIndex(old.copy(anchorBlockId = "rebuilt-0"), history))
        assertEquals(null, restoredConversationIndex(old.copy(anchorSignature = "missing"), history))
        assertEquals(null, restoredConversationIndex(old, emptyList()))
    }

    private fun block(id: String, text: String = id) = MobileTranscriptBlock(
        id = id,
        kind = MobileTranscriptKind.OUTPUT,
        text = text,
    )
}
