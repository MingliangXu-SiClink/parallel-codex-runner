package com.parallelcodexrunner.remote.ui

import android.content.Context
import android.content.ContextWrapper
import android.content.SharedPreferences
import android.os.SystemClock
import android.util.Log
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.platform.app.InstrumentationRegistry
import java.util.UUID
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test

class ConversationViewportNavigationTest {
    @get:Rule
    val compose = createComposeRule()

    private lateinit var isolatedContext: Context
    private lateinit var prefsPrefix: String

    @Before
    fun prepareIsolatedViewportPreferences() {
        prefsPrefix = "viewport_nav_qa_${UUID.randomUUID()}_"
        isolatedContext = object : ContextWrapper(InstrumentationRegistry.getInstrumentation().targetContext) {
            override fun getSharedPreferences(name: String, mode: Int): SharedPreferences =
                baseContext.getSharedPreferences(prefsPrefix + name, mode)
        }
    }

    @After
    fun cleanIsolatedViewportPreferences() {
        isolatedContext.deleteSharedPreferences(prefsPrefix + "pcr_conversation_viewports")
    }

    @Test
    fun switchingAgentsKeepsHistoryAndReplacesOnlyTheCurrentAnswer() {
        val agents = listOf(1, 2)
        val initial = MainUiState(
            selectedMacId = "mac",
            selectedWorkspaceId = "workspace",
            visibleRunId = "run",
            runStatus = "completed",
            runPrompt = "Current question",
            conversationHistory = listOf(
                MobileTranscriptBlock("u", MobileTranscriptKind.USER, "Earlier question", isHistorical = true),
                MobileTranscriptBlock("a", MobileTranscriptKind.OUTPUT, "Earlier answer", isHistorical = true),
            ),
            agentSummaries = agents.map {
                AgentSummary(it, "success", null, null, false, false, true, true, true)
            },
            selectedAgent = 1,
            agentTranscripts = agents.associateWith { agent ->
                MobileAgentTranscript(
                    // Cursors are local to an agent. Matching row IDs must not retain old text.
                    blocks = listOf(MobileTranscriptBlock("event-1", MobileTranscriptKind.OUTPUT, "Reply $agent")),
                    hasMore = false,
                )
            },
        )
        var state by mutableStateOf(initial)
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.CHINESE) {
                MaterialTheme {
                    AgentConversation(
                        state = state,
                        modifier = Modifier.fillMaxSize(),
                        scrollable = true,
                        viewportStore = remember { ConversationViewportStore(isolatedContext) },
                        onSelectAgent = { state = state.copy(selectedAgent = it) },
                        onLoadWorkOperation = { _, _ -> error("No work operations") },
                    )
                }
            }
        }
        compose.onNodeWithText("Reply 1").assertIsDisplayed()
        repeat(4) { iteration ->
            val target = if (iteration % 2 == 0) 2 else 1
            val tab = compose.onNodeWithContentDescription("Agent $target 已完成").assertIsDisplayed()
            val start = SystemClock.elapsedRealtime()
            tab.performClick()
            tab.assertIsSelected()
            compose.onNodeWithText("Earlier question").assertIsDisplayed()
            compose.onNodeWithText("Earlier answer").assertIsDisplayed()
            compose.onNodeWithText("Current question").assertIsDisplayed()
            compose.onNodeWithText("Reply $target").assertIsDisplayed()
            compose.onNodeWithText("Reply ${3 - target}").assertDoesNotExist()
            Log.i("PcrNavigationTest", "agent=$target elapsedMs=${SystemClock.elapsedRealtime() - start}")
        }
    }

    @Test
    fun restoresTheExactAgentPositionAfterReturningFromWorkspaceList() {
        val blocks = buildList {
            repeat(29) { index ->
                add(
                    MobileTranscriptBlock(
                        id = "event-$index",
                        kind = if (index % 3 == 0) {
                            MobileTranscriptKind.COMMAND
                        } else {
                            MobileTranscriptKind.THOUGHT
                        },
                        text = "Block $index\n" + "content ".repeat(32),
                    ),
                )
            }
            add(
                MobileTranscriptBlock(
                    id = "event-final-thought",
                    kind = MobileTranscriptKind.THOUGHT,
                    text = "Final reasoning\n" + "reasoning ".repeat(48),
                ),
            )
            add(
                MobileTranscriptBlock(
                    id = "event-final-answer",
                    kind = MobileTranscriptKind.OUTPUT,
                    text = buildString {
                        appendLine("## Final answer")
                        repeat(48) { appendLine("- Result line $it with `inline code`") }
                    },
                ),
            )
        }
        val state = MainUiState(
            selectedMacId = "mac",
            selectedWorkspaceId = "workspace",
            visibleRunId = "run",
            runStatus = "completed",
            runPrompt = "Prompt",
            agentSummaries = listOf(
                AgentSummary(6, "success", null, null, true, false, true, true, true),
            ),
            selectedAgent = 6,
            agentTranscripts = mapOf(6 to MobileAgentTranscript(blocks = blocks)),
        )
        val formattedBlocks = MobileTranscriptFormatter.visibleBlocks(
            prompt = state.runPrompt,
            transcript = state.agentTranscripts.getValue(6),
        )
        val visibleBlocks = MobileConversationPresentation.visibleBlocks(
            blocks = formattedBlocks,
            runId = state.visibleRunId.orEmpty(),
            agent = state.selectedAgent ?: 6,
            workExpanded = false,
        )
        val viewportKey = listOf("mac", "workspace", "run", "6").joinToString("\u001f")
        lateinit var store: ConversationViewportStore
        var showConversation by mutableStateOf(true)
        var storeGeneration by mutableIntStateOf(0)

        compose.setContent {
            store = remember(isolatedContext, storeGeneration) { ConversationViewportStore(isolatedContext) }
            if (showConversation) {
                AgentConversation(
                    state = state,
                    modifier = Modifier.fillMaxSize(),
                    scrollable = true,
                    viewportStore = store,
                    onLoadWorkOperation = { _, _ -> error("This fixture has no work operations") },
                )
            }
        }
        compose.waitForIdle()

        val targetIndex = visibleBlocks.lastIndex
        val before = store.get(viewportKey, visibleBlocks)
        runBlocking(Dispatchers.Main) { before.listState.scrollToItem(targetIndex, 240) }
        compose.waitUntil(5_000) { before.listState.firstVisibleItemIndex == targetIndex }
        val expectedIndex = before.listState.firstVisibleItemIndex
        val expectedOffset = before.listState.firstVisibleItemScrollOffset

        compose.runOnIdle {
            store.saveAll()
            showConversation = false
        }
        compose.waitForIdle()
        compose.runOnIdle {
            storeGeneration += 1
            showConversation = true
        }
        compose.waitForIdle()

        val restored = store.get(viewportKey, visibleBlocks)
        compose.waitUntil(5_000) {
            restored.listState.firstVisibleItemIndex == expectedIndex
        }
        assertEquals(expectedIndex, restored.listState.firstVisibleItemIndex)
        assertEquals(expectedOffset, restored.listState.firstVisibleItemScrollOffset)
    }
}
