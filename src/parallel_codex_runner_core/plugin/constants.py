"""Shared immutable constants for PluginRunManager and its domain mixins."""

from __future__ import annotations

import re

ACTIVE_RUN_STATES = {"preparing", "running", "stopping"}
FINAL_RUN_STATES = {"finalized", "discarded"}
REPLAY_ONLY_PROGRESS_EVENTS = frozenset({"agent_line", "agent_tokens", "agent_phase", "run_phase"})
MAX_EVENT_PAGE = 250
DEFAULT_EVENT_PAGE_BYTES = 512 * 1024
MAX_EVENT_PAGE_BYTES = 640 * 1024
DEFAULT_RUN_LIST_PAGE_BYTES = 512 * 1024
MAX_RUN_LIST_PAGE_BYTES = 640 * 1024
MAX_DIFF_PAGE_CHARS = 100_000
MAX_STORAGE_SUMMARY_RUNS = 100
UNMANAGED_STORAGE_CACHE_SECONDS = 30.0
RUN_ID_PATTERN = re.compile(r"^pcr-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$")
RESUME_CACHE_SIZE = 32
RESUME_COMPLETE_CACHE_SECONDS = 30.0
RESUME_INCOMPLETE_CACHE_SECONDS = 2.0
