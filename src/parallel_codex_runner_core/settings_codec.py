"""Single canonical codec for PCR run/workspace setting vocabularies.

PCR historically spoke four overlapping dialects for the same settings:

* canonical snake_case RPC fields (``recommend_by``, ``fast_mode``, ``runs_dir``)
* on-disk UPPER_SNAKE workspace keys (``RECOMMEND_BY``, ``FAST``, ``RUNS_DIR``)
* the durable follow-up queue wire format (``recommendation``, ``fast``,
  ``runs_directory``, ``codex_executable``) consumed by macOS/Android clients
* run execution argument names (``num_agents``, ``serial``, ``no_sync_back``)

``CANONICAL_SETTING_SPECS`` is the one mapping table between them; every
conversion helper below is driven by it. Wire formats are frozen: the helpers
reproduce the historical outputs byte-for-byte so existing clients, queued
items and command journals remain valid.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping

from .codex_models import fast_mode_name, normalize_fast, read_fast
from .models import AgentSpec
from .continuation_source import DEFAULT_RECOMMEND_BY, RECOMMENDATION_MODES


EXECUTION_MODES = frozenset({"parallel", "serial"})
AUTOMATIC_MAX_PARALLEL_VALUES = frozenset({None, "", "auto", "automatic"})


@dataclass(frozen=True)
class SettingSpec:
    """One setting expressed in every PCR vocabulary.

    ``lookup_keys`` lists the request names accepted when normalizing, in
    precedence order (the first present key wins). The order deliberately
    mirrors historical follow-up behaviour, where the durable wire name beats
    the RPC name, so already-queued items keep their meaning.
    """

    canonical: str
    disk_key: str | None = None
    wire_key: str | None = None
    dispatch_key: str | None = None
    lookup_keys: tuple[str, ...] = ()
    workspace_field: str | None = None

    @property
    def aliases(self) -> tuple[str, ...]:
        return tuple(key for key in self.lookup_keys if key != self.canonical)


def _spec(
    canonical: str,
    *,
    disk_key: str | None = None,
    wire_key: str | None = "",
    dispatch_key: str | None = "",
    lookup_keys: tuple[str, ...] = (),
    workspace_field: str | None = "",
) -> SettingSpec:
    return SettingSpec(
        canonical=canonical,
        disk_key=disk_key,
        wire_key=canonical if wire_key == "" else wire_key,
        dispatch_key=canonical if dispatch_key == "" else dispatch_key,
        lookup_keys=lookup_keys or (canonical,),
        workspace_field=(
            (canonical if disk_key else None)
            if workspace_field == ""
            else workspace_field
        ),
    )


CANONICAL_SETTING_SPECS: tuple[SettingSpec, ...] = (
    _spec("agent_specs", disk_key=None),
    _spec(
        "agents",
        disk_key="AGENTS",
        dispatch_key="num_agents",
        lookup_keys=("agents", "num_agents"),
    ),
    _spec("synthesis_agents", disk_key="SYNTHESIS_AGENTS"),
    _spec("follow_up_delay", disk_key="FOLLOW_UP_DELAY"),
    # Dispatch bodies express execution as the run argument ``serial``.
    _spec("execution", disk_key="EXECUTION", dispatch_key="serial"),
    # Disk stores automatic parallelism as MAX_PARALLEL == "auto".
    _spec("automatic_max_parallel", disk_key=None, workspace_field=None),
    _spec("max_parallel", disk_key="MAX_PARALLEL"),
    _spec("subagents", disk_key="SUBAGENTS"),
    _spec("subagents_limit", disk_key="SUBAGENTS_LIMIT"),
    _spec(
        "recommend_by",
        disk_key="RECOMMEND_BY",
        wire_key="recommendation",
        lookup_keys=("recommendation", "recommend_by"),
    ),
    _spec("model", disk_key="MODEL"),
    _spec("effort", disk_key="EFFORT"),
    _spec(
        "fast_mode",
        disk_key="FAST",
        wire_key="fast",
        lookup_keys=("fast_mode", "fast"),
        workspace_field="fast",
    ),
    _spec("synthesis_model", disk_key="SYNTHESIS_MODEL"),
    _spec("synthesis_effort", disk_key="SYNTHESIS_EFFORT"),
    _spec(
        "synthesis_fast_mode",
        disk_key="SYNTHESIS_FAST",
        wire_key="synthesis_fast",
        lookup_keys=("synthesis_fast_mode", "synthesis_fast"),
        workspace_field="synthesis_fast",
    ),
    _spec("sync_back", disk_key="SYNC_BACK"),
    _spec("keep_workspaces", disk_key="KEEP_WORKSPACES"),
    # Resume selection is part of queued settings but never re-dispatched:
    # a continuation always resumes its own source run.
    _spec("resume_session_id", disk_key="RESUME", dispatch_key=None),
    _spec(
        "resume_include_non_interactive",
        disk_key="RESUME_INCLUDE_NON_INTERACTIVE",
        dispatch_key=None,
    ),
    _spec(
        "runs_dir",
        disk_key="RUNS_DIR",
        wire_key="runs_directory",
        lookup_keys=("runs_directory", "runs_dir"),
    ),
    _spec(
        "codex_bin",
        disk_key="CODEX_BIN",
        wire_key="codex_executable",
        lookup_keys=("codex_executable", "codex_bin"),
    ),
)

SETTING_SPECS_BY_CANONICAL: Mapping[str, SettingSpec] = MappingProxyType(
    {spec.canonical: spec for spec in CANONICAL_SETTING_SPECS}
)
CANONICAL_SETTING_NAMES: tuple[str, ...] = tuple(
    spec.canonical for spec in CANONICAL_SETTING_SPECS
)
# Legacy name -> canonical name (follow-up wire aliases plus ``num_agents``).
LEGACY_SETTING_ALIASES: Mapping[str, str] = MappingProxyType(
    {
        alias: spec.canonical
        for spec in CANONICAL_SETTING_SPECS
        for alias in spec.aliases
    }
)
# Disk UPPER_SNAKE key -> canonical name.
DISK_KEY_TO_CANONICAL: Mapping[str, str] = MappingProxyType(
    {
        spec.disk_key: spec.canonical
        for spec in CANONICAL_SETTING_SPECS
        if spec.disk_key
    }
)
# Disk UPPER_SNAKE key -> ``WorkspaceSettings`` dataclass field.
WORKSPACE_DISK_FIELDS: Mapping[str, str] = MappingProxyType(
    {
        **{
            spec.disk_key: spec.workspace_field
            for spec in CANONICAL_SETTING_SPECS
            if spec.disk_key and spec.workspace_field
        },
        "FOLLOW_UP_QUEUE": "follow_up_queue",
    }
)
# Run execution (argparse) names and how they relate to canonical settings.
RUN_EXECUTION_KEYS: Mapping[str, str] = MappingProxyType(
    {
        "num_agents": "agents",  # num_agents == agents
        "serial": "execution",  # serial == (execution == "serial")
        "no_sync_back": "sync_back",  # no_sync_back == (not sync_back)
    }
)
_FAST_PREFIXES: Mapping[str, str] = MappingProxyType(
    {"fast_mode": "", "synthesis_fast_mode": "synthesis_"}
)


def _bounded_int(
    value: object,
    default: int,
    *,
    minimum: int = 0,
    maximum: int = 4_096,
) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    return min(maximum, max(minimum, parsed))


def _optional_text(value: object, default: str = "") -> str:
    return str(value or default).strip()


def _execution_is_valid(value: object) -> bool:
    return (
        value is not None
        and _optional_text(value, "parallel").lower() in EXECUTION_MODES
    )


def normalize_setting_aliases(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Read canonical or legacy setting names into canonical names.

    Unknown and extra fields are preserved untouched; recognised legacy alias
    keys are replaced by their canonical key. Values are not validated here
    (see :func:`to_follow_up_wire_settings`), except fast-mode values, which
    are resolved through :func:`read_fast` because legacy and canonical keys
    may coexist with their own precedence rules.
    """

    source = dict(raw) if isinstance(raw, Mapping) else {}
    consumed = set(LEGACY_SETTING_ALIASES)
    result: dict[str, Any] = {
        key: value for key, value in source.items() if key not in consumed
    }
    for spec in CANONICAL_SETTING_SPECS:
        present = [key for key in spec.lookup_keys if key in source]
        if not present:
            continue
        prefix = _FAST_PREFIXES.get(spec.canonical)
        if prefix is not None:
            result[spec.canonical] = read_fast(source, prefix)
        else:
            result[spec.canonical] = source[present[0]]
    # ``serial`` (run argument) supplies execution only when execution is
    # missing or unusable, matching historical follow-up behaviour.
    if "serial" in source and not _execution_is_valid(source.get("execution")):
        result["execution"] = "serial" if source.get("serial") is True else "parallel"
    return result


def _wire_fast(canonical: Mapping[str, Any], key: str) -> str:
    if key in canonical:
        return fast_mode_name(canonical[key])
    return fast_mode_name(read_fast(canonical, _FAST_PREFIXES[key]))


def to_follow_up_wire_settings(canonical: Mapping[str, Any]) -> dict[str, Any]:
    """Emit the durable follow-up queue settings format used by clients.

    ``canonical`` is the output of :func:`normalize_setting_aliases`.
    """

    settings = canonical if isinstance(canonical, Mapping) else {}
    agents = _bounded_int(settings.get("agents"), 4, minimum=1)
    execution = _optional_text(settings.get("execution"), "parallel").lower()
    if execution not in EXECUTION_MODES:
        execution = "parallel"
    automatic = settings.get("automatic_max_parallel")
    if not isinstance(automatic, bool):
        automatic = settings.get("max_parallel") in AUTOMATIC_MAX_PARALLEL_VALUES
    recommendation = _optional_text(
        settings.get("recommend_by"), DEFAULT_RECOMMEND_BY
    ).lower()
    if recommendation not in RECOMMENDATION_MODES:
        recommendation = DEFAULT_RECOMMEND_BY
    specs = []
    for entry in settings.get("agent_specs") or []:
        spec = AgentSpec.from_mapping(entry)
        if spec is not None:
            specs.append({**({"id": entry["id"]} if entry.get("id") else {}), **spec.to_dict()})
    return {
        **({"agent_specs": specs} if "agent_specs" in settings else {}),
        "agents": sum(spec["count"] for spec in specs) or agents,
        "synthesis_agents": _bounded_int(
            settings.get("synthesis_agents"), 2, minimum=0
        ),
        "follow_up_delay": _bounded_int(
            settings.get("follow_up_delay"), 60, minimum=0, maximum=86_400
        ),
        "execution": execution,
        "automatic_max_parallel": automatic,
        "max_parallel": _bounded_int(
            settings.get("max_parallel"), agents, minimum=1
        ),
        "subagents": settings.get("subagents") is True,
        "subagents_limit": _bounded_int(
            settings.get("subagents_limit"), 8, minimum=1
        ),
        "recommendation": recommendation,
        "model": _optional_text(settings.get("model")),
        "effort": _optional_text(settings.get("effort")),
        "fast": _wire_fast(settings, "fast_mode"),
        "synthesis_model": _optional_text(settings.get("synthesis_model")),
        "synthesis_effort": _optional_text(settings.get("synthesis_effort")),
        "synthesis_fast": _wire_fast(settings, "synthesis_fast_mode"),
        "sync_back": settings.get("sync_back") is not False,
        "keep_workspaces": settings.get("keep_workspaces") is True,
        "resume_session_id": _optional_text(settings.get("resume_session_id")),
        "resume_include_non_interactive": (
            settings.get("resume_include_non_interactive") is True
        ),
        "runs_directory": _optional_text(settings.get("runs_dir")),
        "codex_executable": _optional_text(settings.get("codex_bin"), "codex")
        or "codex",
    }


def canonical_follow_up_settings(value: object) -> dict[str, Any]:
    """Normalize any client setting vocabulary into the durable queue format."""

    raw = dict(value) if isinstance(value, Mapping) else {}
    return to_follow_up_wire_settings(normalize_setting_aliases(raw))


def to_run_dispatch_body(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Build the setting fields of a ``turns.continue`` request body.

    Accepts follow-up wire settings, canonical settings or legacy aliases.
    The key order is part of the dispatched body and must stay stable.
    """

    wire = canonical_follow_up_settings(settings)
    serial = wire["execution"] == "serial"
    return {
        "num_agents": wire["agents"],
        **({"agent_specs": wire["agent_specs"]} if "agent_specs" in wire else {}),
        "max_parallel": (
            1
            if serial
            else None
            if wire["automatic_max_parallel"]
            else wire["max_parallel"]
        ),
        "automatic_max_parallel": wire["automatic_max_parallel"],
        "serial": serial,
        "recommend_by": wire["recommendation"],
        "model": wire["model"],
        "effort": wire["effort"],
        "fast_mode": wire["fast"],
        "synthesis_agents": wire["synthesis_agents"],
        "follow_up_delay": wire["follow_up_delay"],
        "synthesis_model": wire["synthesis_model"],
        "synthesis_effort": wire["synthesis_effort"],
        "synthesis_fast_mode": wire["synthesis_fast"],
        "sync_back": wire["sync_back"],
        "keep_workspaces": wire["keep_workspaces"],
        "subagents": wire["subagents"],
        "subagents_limit": wire["subagents_limit"],
        "runs_dir": wire["runs_directory"],
        "codex_bin": wire["codex_executable"],
        "confirm_large_run": True,
    }


def from_run_execution_args(args: Mapping[str, Any]) -> dict[str, Any]:
    """Translate run argument names (``num_agents``/``serial``/``no_sync_back``)."""

    result = normalize_setting_aliases(
        {key: value for key, value in args.items() if key != "no_sync_back"}
    )
    if "no_sync_back" in args and "sync_back" not in args:
        result["sync_back"] = not bool(args["no_sync_back"])
    return result


def to_run_execution_args(canonical: Mapping[str, Any]) -> dict[str, Any]:
    """Express canonical ``agents``/``execution``/``sync_back`` as run arguments."""

    result: dict[str, Any] = {}
    if "agents" in canonical:
        result["num_agents"] = canonical["agents"]
    if "execution" in canonical:
        result["serial"] = _optional_text(canonical["execution"]).lower() == "serial"
    if "sync_back" in canonical:
        result["no_sync_back"] = canonical["sync_back"] is False
    return result


def from_workspace_disk_settings(disk: Mapping[str, Any]) -> dict[str, Any]:
    """Read on-disk UPPER_SNAKE workspace settings into canonical names.

    Only keys present on disk are emitted. Disk sentinels are decoded:
    ``MAX_PARALLEL == "auto"`` and ``RESUME == "NO"``.
    """

    source = disk if isinstance(disk, Mapping) else {}
    result: dict[str, Any] = {}
    for disk_key, canonical in DISK_KEY_TO_CANONICAL.items():
        if disk_key not in source:
            continue
        value = source[disk_key]
        if canonical == "max_parallel":
            automatic = (
                not isinstance(value, (list, dict))
                and value in AUTOMATIC_MAX_PARALLEL_VALUES
            )
            result["automatic_max_parallel"] = automatic
            value = None if automatic else value
        elif canonical == "resume_session_id":
            text = _optional_text(value)
            value = None if not text or text.upper() == "NO" else text
        result[canonical] = value
    if "FOLLOW_UP_QUEUE" in source:
        result["follow_up_queue"] = source["FOLLOW_UP_QUEUE"]
    return result


def to_workspace_disk_settings(canonical: Mapping[str, Any]) -> dict[str, Any]:
    """Write canonical (or legacy-aliased) settings as on-disk UPPER_SNAKE keys.

    Only settings present in ``canonical`` are emitted, so the result can be
    used as a partial update. Encodings match ``WorkspaceSettings.to_mapping``.
    Raises ``ValueError`` for invalid fast-mode values.
    """

    source = dict(canonical) if isinstance(canonical, Mapping) else {}
    settings = normalize_setting_aliases(source)
    result: dict[str, Any] = {}
    for spec in CANONICAL_SETTING_SPECS:
        if not spec.disk_key or spec.canonical not in settings:
            continue
        value = settings[spec.canonical]
        if spec.canonical in _FAST_PREFIXES:
            # Encode the caller's own value, exactly like settings updates do.
            present = [key for key in spec.lookup_keys if key in source]
            value = normalize_fast(source[present[0]])
        elif spec.canonical == "max_parallel":
            value = (
                "auto"
                if settings.get("automatic_max_parallel") is True or value is None
                else value
            )
        elif spec.canonical == "resume_session_id":
            value = _optional_text(value) or "NO"
        elif spec.canonical == "codex_bin":
            value = _optional_text(value) or "codex"
        elif spec.canonical in {
            "model",
            "effort",
            "synthesis_model",
            "synthesis_effort",
            "runs_dir",
        }:
            value = value or ""
        result[spec.disk_key] = value
    if (
        "max_parallel" not in settings
        and settings.get("automatic_max_parallel") is True
    ):
        result["MAX_PARALLEL"] = "auto"
    if "follow_up_queue" in settings:
        result["FOLLOW_UP_QUEUE"] = settings["follow_up_queue"]
    return result


__all__ = [
    "AUTOMATIC_MAX_PARALLEL_VALUES",
    "CANONICAL_SETTING_NAMES",
    "CANONICAL_SETTING_SPECS",
    "DISK_KEY_TO_CANONICAL",
    "EXECUTION_MODES",
    "LEGACY_SETTING_ALIASES",
    "RECOMMENDATION_MODES",
    "RUN_EXECUTION_KEYS",
    "SETTING_SPECS_BY_CANONICAL",
    "SettingSpec",
    "WORKSPACE_DISK_FIELDS",
    "canonical_follow_up_settings",
    "from_run_execution_args",
    "from_workspace_disk_settings",
    "normalize_setting_aliases",
    "to_follow_up_wire_settings",
    "to_run_dispatch_body",
    "to_run_execution_args",
    "to_workspace_disk_settings",
]
