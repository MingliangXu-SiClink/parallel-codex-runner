package com.parallelcodexrunner.remote.ui

import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import com.parallelcodexrunner.remote.data.ResumeHistoryEntry
import org.junit.Rule
import org.junit.Test

class ConversationInterruptionTest {
    @get:Rule
    val compose = createComposeRule()

    @Test
    fun interruptedHistoryKeepsThePromptAndShowsLocalizedStatus() {
        val notice = "<turn_aborted>\nThe user interrupted the previous turn on purpose. Any running unified exec processes may still be running in the background. If any tools/commands were aborted, they may have partially executed.\n</turn_aborted>"
        val language = mutableStateOf(AppLanguage.CHINESE)
        val state = MainUiState(
            selectedMacId = "interruption-test-mac",
            selectedWorkspaceId = "interruption-test-workspace",
            conversationHistory = MobileTranscriptFormatter.historyBlocks(listOf(
                ResumeHistoryEntry("user", notice, id = "cancel-one"),
                ResumeHistoryEntry("user", "Keep my prompt\n$notice", id = "prompt-two"),
            )),
        )
        compose.setContent {
            val context = LocalContext.current.applicationContext
            val store = remember { ConversationViewportStore(context) }
            CompositionLocalProvider(LocalAppLanguage provides language.value) {
                MaterialTheme {
                    AgentConversation(state, Modifier.fillMaxSize(), viewportStore = store,
                        onLoadWorkOperation = { _, _ -> error("This fixture has no work operations") })
                }
            }
        }
        for ((selectedLanguage, label) in listOf(
            AppLanguage.CHINESE to "回复已中断",
            AppLanguage.ENGLISH to "Response interrupted",
        )) {
            compose.runOnIdle { language.value = selectedLanguage }
            compose.onNodeWithText("Keep my prompt").assertIsDisplayed()
            compose.onAllNodesWithText(label).assertCountEquals(2)
            compose.onAllNodesWithText("<turn_aborted>", substring = true).assertCountEquals(0)
        }
    }
}
