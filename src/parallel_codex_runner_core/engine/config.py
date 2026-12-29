"""Typed, UI-independent execution configuration for PCR runs.

This module must stay importable without ``argparse``, ``rich``, ``tqdm``,
``loguru`` or any TUI module: it is imported by ``app`` itself, by the plugin
worker and by the plugin runtime.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, Mapping, Optional, Tuple, Union

from ..continuation_source import DEFAULT_RECOMMEND_BY

__all__ = ["RunConfig", "RunValidationError"]

# Mirrors ``DEFAULT_FOLLOW_UP_DELAY_SECONDS`` / ``DEFAULT_SUBAGENTS_LIMIT``.
# They are duplicated here (instead of imported) so that ``app`` can import
# this module without an import cycle. Callers that own the canonical
# constants pass them explicitly to :meth:`RunConfig.from_run_config`.
DEFAULT_FOLLOW_UP_DELAY = 60
DEFAULT_SUBAGENTS_LIMIT = 8

_UNSET: Any = object()


class RunValidationError(ValueError):
    """A run configuration was rejected before (or while) starting a run.

    ``code`` mirrors ``SystemExit.code`` so legacy entry points can re-raise
    ``SystemExit(error.code)`` with exactly the message/exit status they used
    to produce.
    """

    def __init__(self, message: str = "", *, code: Any = _UNSET) -> None:
        super().__init__(message)
        self.message = message
        self.code = message if code is _UNSET else code

    @property
    def exit_code(self) -> int:
        code = self.code
        if code is None:
            return 0
        if isinstance(code, int) and not isinstance(code, bool):
            return code
        return 1

    @classmethod
    def from_system_exit(cls, exc: SystemExit) -> "RunValidationError":
        code = exc.code
        return cls("" if code is None else str(code), code=code)

    def __str__(self) -> str:
        return self.message


PathLike = Union[str, Path]


@dataclass
class RunConfig:
    """Every execution field consumed by ``validate_args``, ``run_once``,
    ``run_additional_agents`` and ``run_synthesis_refresh``.

    Values are stored as given (no path resolution, no normalization):
    normalization stays the job of ``validate_args`` so CLI and plugin paths
    keep identical semantics. ``extra_fields`` carries forward-compatible CLI
    flags and runtime-only attributes (cancel events, coordinators, ...)
    verbatim, preserving object identity.
    """

    workspace: Optional[PathLike] = None
    num_agents: int = 1
    synthesis_agents: int = 0
    model: Optional[str] = None
    effort: Optional[str] = None
    fast: Any = False
    synthesis_model: Optional[str] = None
    synthesis_effort: Optional[str] = None
    synthesis_fast: Any = False
    recommend_by: str = DEFAULT_RECOMMEND_BY
    serial: bool = False
    max_parallel: Optional[int] = None
    no_sync_back: bool = False
    keep_workspaces: bool = False
    workspace_mode: Optional[str] = None
    resume: bool = False
    resume_session_id: Optional[str] = None
    resume_include_non_interactive: bool = False
    runs_dir: Optional[PathLike] = None
    codex_bin: str = "codex"
    agent_specs: Optional[Dict[int, Dict[str, Any]]] = None
    developer_instructions: Optional[str] = None
    execution_settings_resolved: bool = False
    follow_up_delay: int = DEFAULT_FOLLOW_UP_DELAY
    subagents: bool = False
    subagents_limit: int = DEFAULT_SUBAGENTS_LIMIT
    prompt: Optional[str] = None
    prompt_file: Optional[PathLike] = None
    extra_fields: Dict[str, Any] = field(default_factory=dict)

    # Fields that are only emitted into a namespace when explicitly set, so a
    # namespace built from RunConfig never gains attributes that the legacy
    # hand-written namespaces did not have (``getattr(args, x, default)``
    # lookups therefore keep their historic defaults).
    _OPTIONAL_NAMESPACE_FIELDS = ("developer_instructions",)

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    @classmethod
    def field_names(cls) -> Tuple[str, ...]:
        return tuple(f.name for f in dataclasses.fields(cls) if f.name != "extra_fields")

    @classmethod
    def from_namespace(cls, args: Any) -> "RunConfig":
        """Snapshot an ``argparse.Namespace``-like object (or mapping).

        The caller's object is never mutated; unknown attributes are copied
        into ``extra_fields`` by reference.
        """
        if isinstance(args, RunConfig):
            return dataclasses.replace(args, extra_fields=dict(args.extra_fields))
        if isinstance(args, Mapping):
            source: Dict[str, Any] = dict(args)
        else:
            try:
                source = dict(vars(args))
            except TypeError:
                source = {
                    name: getattr(args, name)
                    for name in cls.field_names()
                    if hasattr(args, name)
                }
        names = set(cls.field_names())
        values: Dict[str, Any] = {name: source[name] for name in names if name in source}
        if isinstance(values.get("agent_specs"), dict):
            values["agent_specs"] = dict(values["agent_specs"])
        extra = {key: value for key, value in source.items() if key not in names}
        return cls(**values, extra_fields=extra)

    @classmethod
    def from_run_config(
        cls,
        config: Mapping[str, Any],
        *,
        workspace: PathLike,
        runs_dir: Optional[PathLike] = None,
        codex_bin: str = "codex",
        resume_session_id: Optional[str] = None,
        prompt: Optional[str] = None,
        num_agents: Optional[int] = None,
        developer_instructions: Optional[str] = None,
        no_sync_back: bool = True,
        keep_workspaces: bool = True,
        default_follow_up_delay: int = DEFAULT_FOLLOW_UP_DELAY,
        default_subagents_limit: int = DEFAULT_SUBAGENTS_LIMIT,
        cancel_event: Any = _UNSET,
        agent_cancel_events: Any = _UNSET,
        imported_chatgpt_context: Any = _UNSET,
        extra_fields: Optional[Mapping[str, Any]] = None,
        fast_reader: Optional[Callable[..., Any]] = None,
    ) -> "RunConfig":
        """Build the plugin execution config from a persisted run ``config``.

        Replaces the hand-assembled ``argparse.Namespace`` objects formerly
        duplicated in ``plugin/worker.py`` and ``plugin_runtime.py``; values
        and defaults are identical to those implementations. The plugin owns
        review, finalization and cleanup, hence ``no_sync_back`` and
        ``keep_workspaces`` default to ``True``.
        """
        if fast_reader is None:
            from ..codex_models import read_fast as fast_reader  # local: avoid import cycles

        follow_up_delay = config.get("follow_up_delay")
        extra: Dict[str, Any] = {"defer_recommendation": True}
        if cancel_event is not _UNSET:
            extra["cancel_event"] = cancel_event
        if agent_cancel_events is not _UNSET:
            extra["agent_cancel_events"] = agent_cancel_events
        if imported_chatgpt_context is not _UNSET:
            extra["imported_chatgpt_context"] = imported_chatgpt_context
        if extra_fields:
            extra.update(extra_fields)

        if codex_bin and codex_bin != "codex":
            effective_codex_bin = str(codex_bin)
        else:
            effective_codex_bin = str(config.get("codex_bin") or codex_bin or "codex")

        raw_specs = config.get("agent_specs")
        if isinstance(raw_specs, Mapping):
            parsed_agent_specs = {
                int(k): dict(v)
                for k, v in raw_specs.items()
                if isinstance(v, Mapping)
            }
        else:
            parsed_agent_specs = {
                int(spec["idx"]): dict(spec)
                for spec in (raw_specs or [])
                if isinstance(spec, Mapping) and "idx" in spec
            }

        raw_num_agents = (
            num_agents
            if num_agents is not None
            else (
                config["num_agents"]
                if "num_agents" in config
                else config["agents"]
            )
        )

        return cls(
            prompt=prompt,
            prompt_file=None,
            num_agents=int(raw_num_agents),
            max_parallel=config.get("max_parallel"),
            serial=bool(config.get("serial")),
            recommend_by=str(config.get("recommend_by") or DEFAULT_RECOMMEND_BY),
            workspace=workspace,
            runs_dir=runs_dir if runs_dir is not None else config.get("runs_dir"),
            codex_bin=effective_codex_bin,
            model=config.get("model"),
            effort=config.get("effort"),
            fast=fast_reader(config),
            agent_specs=parsed_agent_specs,
            execution_settings_resolved=bool(config.get("model") and config.get("effort")),
            synthesis_agents=int(config.get("synthesis_agents") or 0),
            synthesis_model=config.get("synthesis_model"),
            synthesis_effort=config.get("synthesis_effort"),
            synthesis_fast=fast_reader(config, "synthesis_"),
            follow_up_delay=int(
                follow_up_delay if follow_up_delay is not None else default_follow_up_delay
            ),
            subagents=bool(config.get("subagents", False)),
            subagents_limit=int(config.get("subagents_limit") or default_subagents_limit),
            resume=False,
            resume_session_id=(
                resume_session_id
                if resume_session_id is not None
                else config.get("resume_session_id")
            ),
            resume_include_non_interactive=False,
            no_sync_back=bool(no_sync_back),
            keep_workspaces=bool(keep_workspaces),
            workspace_mode=config.get("workspace_mode", "isolated"),
            developer_instructions=developer_instructions,
            extra_fields=extra,
        )

    # ------------------------------------------------------------------
    # Conversion
    # ------------------------------------------------------------------
    def replace(self, **changes: Any) -> "RunConfig":
        """Return a copy with ``changes`` applied (``extra_fields`` copied)."""
        changes.setdefault("extra_fields", dict(self.extra_fields))
        return dataclasses.replace(self, **changes)

    def as_dict(self) -> Dict[str, Any]:
        """Flat execution mapping: extra fields first, typed fields win."""
        values: Dict[str, Any] = dict(self.extra_fields)
        for name in self.field_names():
            value = getattr(self, name)
            if name in self._OPTIONAL_NAMESPACE_FIELDS and value is None:
                continue
            if name == "agent_specs" and isinstance(value, dict):
                value = dict(value)
            values[name] = value
        return values

    def to_namespace(self) -> SimpleNamespace:
        """Return a fresh execution namespace.

        Each call returns a new object, so in-place normalization performed by
        ``validate_args``/``run_once`` never leaks back into this config.
        """
        return SimpleNamespace(**self.as_dict())
