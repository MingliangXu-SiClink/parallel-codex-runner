"""The original flat API, imported only by legacy callers and the CLI wrapper."""

from .app import *  # noqa: F401,F403
from .codex_cli import *  # noqa: F401,F403
from .codex_models import *  # noqa: F401,F403
from .diffing import *  # noqa: F401,F403
from .models import *  # noqa: F401,F403
from .paths import *  # noqa: F401,F403
from .prompt_history import *  # noqa: F401,F403
from .synthesis import *  # noqa: F401,F403
from .workspace import *  # noqa: F401,F403
from .workspace_config import *  # noqa: F401,F403

# Keep the original module names explicit. A worker importing a new submodule
# before the CLI must not silently change the result of a wildcard import.
from . import (  # noqa: F401
    app, codex_app_server_client, codex_auth, codex_cli, codex_model_cache,
    codex_model_catalog, codex_models, continuation_source, conversation_protocol,
    diffing, engine, history_cache, history_origins, limits, models, paths,
    prepared_history, prompt_history, recommendation, resume_history, scoped_history,
    synthesis, visible_paths, work_operations, workspace, workspace_config,
)
from contextlib import nullcontext  # noqa: F401
from .history_cache import HistoryCandidate, HistoryReadCache  # noqa: F401
from .history_origins import RECOVERY_CONTENT_KIND, RECOVERY_INPUT, retained_recovery_turns  # noqa: F401
from .resume_history import stored_rollout  # noqa: F401
from .visible_paths import (  # noqa: F401
    WorkspacePathMapping, WorkspaceReferenceState, load_session_workspace_mappings,
    rewrite_workspace_references,
)
