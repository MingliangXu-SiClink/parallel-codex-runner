package com.parallelcodexrunner.remote.ui

import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.parallelcodexrunner.remote.data.generated.RecommendationRecord
import androidx.compose.ui.unit.Density
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

class ConversationAgentControlsAccessibilityTest {
    @get:Rule
    val compose = createComposeRule()

    @Test
    fun modelReasonOpensTheWinnerAndReviewAgainIsSeparate() {
        val reason = "解释了为什么需要对照组。"
        val agents = (1..2).map { number ->
            AgentSummary(
                number = number, status = "success", reasoningTokens = number.toLong(), seconds = null,
                recommended = number == 1, rejected = false, workspaceAvailable = true,
                canAccept = true, canContinue = true,
            )
        }
        var selected: Int? = null
        var reviews = 0
        compose.setContent {
            MaterialTheme {
                ResultReviewBar(
                    state = MainUiState(
                        visibleRunId = "run", runStatus = "completed", agentSummaries = agents, selectedAgent = 2,
                        resultReview = RecommendationRecord(status = "ready", count = 2, agent = 1, reason = reason),
                    ),
                    select = { selected = it },
                    reviewAgain = { reviews++ },
                )
            }
        }
        compose.onNodeWithText(reason).assertExists()
        compose.onNodeWithText("切换查看").performClick()
        compose.runOnIdle { assertTrue(selected == 1 && reviews == 0) }
        compose.onNodeWithText("重新评审").performClick()
        compose.runOnIdle { assertTrue(reviews == 1) }
    }

    @Test
    fun compactTwoDigitAgentLabelCanGrowAtLargeFontScale() {
        val agents = (1..14).map { number ->
            AgentSummary(
                number = number,
                status = "success",
                reasoningTokens = null,
                seconds = null,
                recommended = false,
                rejected = false,
                workspaceAvailable = true,
                canAccept = true,
                canContinue = true,
            )
        }

        compose.setContent {
            CompositionLocalProvider(
                LocalDensity provides Density(density = 1f, fontScale = 2f),
            ) {
                MaterialTheme {
                    ConversationAgentSwitchBar(
                        state = MobileConversationAgentSwitchState(
                            runId = "run",
                            agents = agents,
                            selectedAgent = 10,
                            recommendedAgent = null,
                            finalizedAgent = null,
                            selectionEnabled = true,
                        ),
                        listState = rememberLazyListState(),
                        onSelectAgent = {},
                        onOpenAgentDetails = {},
                    )
                }
            }
        }

        compose.waitForIdle()
        val width = compose
            .onNodeWithContentDescription("Agent 10 已完成")
            .fetchSemanticsNode()
            .boundsInRoot
            .width
        assertTrue("Two-digit label must grow beyond the compact minimum", width > 60f)
    }
}
