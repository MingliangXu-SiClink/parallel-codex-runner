"""Headless execution facade over the PCR run pipeline.

``RunEngine`` is the single entry point used by the plugin worker and the
plugin runtime. It never prints, never prompts, never reconfigures the global
loguru logger and reports configuration problems as
:class:`~.config.RunValidationError` instead of ``SystemExit``.

``app`` is imported lazily (``app`` itself imports :mod:`.config` and
:mod:`.events`), and its functions are looked up at call time so tests that
monkeypatch ``app.run_once`` & co. keep working.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Dict, Optional, Sequence

from .config import RunConfig, RunValidationError
from .events import ProgressCallback, RunEventSink

__all__ = ["RunEngine"]


def _default_app_module() -> ModuleType:
    from .. import app as app_module

    return app_module


def _supported_kwargs(func: Callable[..., Any], kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Drop keyword arguments ``func`` cannot accept (e.g. legacy test fakes)."""
    try:
        parameters = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return kwargs
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
        return kwargs
    return {key: value for key, value in kwargs.items() if key in parameters}


_RUNTIME_ATTRIBUTES = (
    "cancel_event",
    "agent_cancel_events",
    "live_candidate_coordinator",
    "live_synthesis_config_coordinator",
    "imported_chatgpt_context",
)


class RunEngine:
    """Headless run orchestration.

    Every method accepts either a :class:`RunConfig` (preferred: executed on a
    fresh, isolated namespace and validated first) or an already validated
    legacy namespace (used as-is, preserving the historic in-place mutation
    contract of the plugin entry points).
    """

    def __init__(self, *, app_module: Optional[ModuleType] = None) -> None:
        self._app_module = app_module

    @property
    def app(self) -> ModuleType:
        return self._app_module if self._app_module is not None else _default_app_module()

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------
    def _validate_namespace(self, namespace: Any) -> None:
        app = self.app
        argument_type_error = getattr(getattr(app, "argparse", None), "ArgumentTypeError", None)
        try:
            app.validate_args(namespace)
        except RunValidationError:
            raise
        except SystemExit as exc:
            raise RunValidationError.from_system_exit(exc) from exc
        except Exception as exc:
            if argument_type_error is not None and isinstance(exc, argument_type_error):
                raise RunValidationError(str(exc)) from exc
            raise

    def validate(self, config: Any) -> None:
        """Validate ``config``.

        A :class:`RunConfig` is validated on a throwaway namespace (the config
        is not modified). A legacy namespace is validated/normalized in place,
        exactly like ``app.validate_args``.
        """
        if isinstance(config, RunConfig):
            self._validate_namespace(config.to_namespace())
        else:
            self._validate_namespace(self._require_namespace(config))

    def prepare(self, config: Any) -> Any:
        """Return a validated execution namespace for ``config``."""
        namespace = self._namespace_for(config)
        if isinstance(config, RunConfig):
            self._validate_namespace(namespace)
        return namespace

    @staticmethod
    def _require_namespace(config: Any) -> Any:
        if config is None:
            raise TypeError("RunEngine requires a RunConfig or an execution namespace")
        return config

    def _namespace_for(self, config: Any) -> Any:
        if isinstance(config, RunConfig):
            return config.to_namespace()
        return self._require_namespace(config)

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------
    def run_once(
        self,
        config: Any,
        prompt: str,
        *,
        progress_callback: ProgressCallback = None,
        cancel_event: Any = None,
        agent_cancel_events: Optional[Dict[int, Any]] = None,
        live_candidate_coordinator: Any = None,
        live_synthesis_config_coordinator: Any = None,
        imported_chatgpt_context: Any = None,
        resume_resolver: Optional[Callable[..., Any]] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Execute one full run headlessly and return a structured result.

        The result contains ``exit_code`` (``0`` success, ``2`` no successful
        agent, ``130`` cancelled), ``ok``, ``cancelled``, ``run_root``,
        ``best_agent``, ``success``, ``synced``, ``synthesis``, ``error`` and
        the execution ``namespace`` (with resolved model/effort settings).
        """
        namespace = self.prepare(config)
        runtime = {
            "cancel_event": cancel_event,
            "agent_cancel_events": agent_cancel_events,
            "live_candidate_coordinator": live_candidate_coordinator,
            "live_synthesis_config_coordinator": live_synthesis_config_coordinator,
            "imported_chatgpt_context": imported_chatgpt_context,
        }
        for name in _RUNTIME_ATTRIBUTES:
            value = runtime[name]
            if value is not None:
                setattr(namespace, name, value)

        kwargs.pop("print_output", None)
        kwargs.pop("headless", None)
        sink = RunEventSink(progress_callback)
        app_run_once = self.app.run_once
        # Only the engine-injected keywords are filtered (legacy fakes may not
        # accept them); caller kwargs are forwarded verbatim.
        call_kwargs = {
            **_supported_kwargs(
                app_run_once,
                {"headless": True, "resume_resolver": resume_resolver},
            ),
            **kwargs,
        }
        try:
            exit_code = app_run_once(namespace, prompt, sink, False, **call_kwargs)
        except SystemExit as exc:
            raise RunValidationError.from_system_exit(exc) from exc
        return self._result(exit_code, sink, namespace)

    @staticmethod
    def _result(exit_code: Any, sink: RunEventSink, namespace: Any) -> Dict[str, Any]:
        try:
            code = int(exit_code)
        except (TypeError, ValueError):
            code = 1
        finished = sink.last_event("run_finished") or {}
        failed = sink.last_event("run_failed") or {}
        prepared = sink.last_event("run_prepared") or {}
        run_root = finished.get("run_root")
        if run_root is None:
            for row in prepared.get("rows") or []:
                if isinstance(row, (list, tuple)) and len(row) == 2 and row[0] == "RUNS_ROOT":
                    run_root = row[1]
        return {
            "exit_code": code,
            "ok": code == 0,
            "cancelled": bool(finished.get("cancelled")) or code == 130,
            "run_root": run_root,
            "best_agent": finished.get("best_agent"),
            "recommendation": finished.get("recommendation"),
            "success": bool(finished.get("success", code == 0)),
            "synced": bool(finished.get("synced", False)),
            "synthesis": finished.get("synthesis"),
            "error": failed.get("message"),
            "namespace": namespace,
        }

    def run_additional_agents(
        self,
        config: Any,
        prompt: str,
        agent_indices: Sequence[int],
        run_root: Path,
        workspace: Path,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        namespace = self.prepare(config)
        if (
            isinstance(config, RunConfig)
            and config.developer_instructions is not None
            and "developer_instructions" not in kwargs
            and not args
        ):
            kwargs["developer_instructions"] = config.developer_instructions
        try:
            return self.app.run_additional_agents(
                namespace, prompt, agent_indices, run_root, workspace, *args, **kwargs
            )
        except SystemExit as exc:
            raise RunValidationError.from_system_exit(exc) from exc

    def run_synthesis_refresh(
        self,
        config: Any,
        prompt: str,
        run_root: Path,
        workspace: Path,
        **kwargs: Any,
    ) -> Any:
        namespace = self.prepare(config)
        try:
            return self.app.run_synthesis_refresh(
                args=namespace,
                prompt=prompt,
                run_root=run_root,
                workspace=workspace,
                **kwargs,
            )
        except SystemExit as exc:
            raise RunValidationError.from_system_exit(exc) from exc

    # ------------------------------------------------------------------
    # Legacy entry points (drop-in replacements for the ``app`` functions
    # historically imported by plugin modules). They keep the old return
    # types and re-raise ``SystemExit`` so worker/runtime error reporting
    # (exit code + bare message) is byte-for-byte unchanged.
    # ------------------------------------------------------------------
    def legacy_validate_args(self, args: Any) -> None:
        try:
            self.validate(args)
        except RunValidationError as exc:
            raise SystemExit(exc.code) from exc

    def legacy_run_once(
        self,
        args: Any,
        prompt: str,
        progress_callback: ProgressCallback = None,
        print_output: bool = True,  # noqa: ARG002 - headless never prints
        **kwargs: Any,
    ) -> int:
        try:
            result = self.run_once(args, prompt, progress_callback=progress_callback, **kwargs)
        except RunValidationError as exc:
            raise SystemExit(exc.code) from exc
        return int(result["exit_code"])

    def legacy_run_additional_agents(
        self,
        args: Any,
        prompt: str,
        agent_indices: Sequence[int],
        run_root: Path,
        workspace: Path,
        *rest: Any,
        **kwargs: Any,
    ) -> Any:
        try:
            return self.run_additional_agents(
                args, prompt, agent_indices, run_root, workspace, *rest, **kwargs
            )
        except RunValidationError as exc:
            raise SystemExit(exc.code) from exc

    def legacy_run_synthesis_refresh(
        self,
        *,
        args: Any,
        prompt: str,
        run_root: Path,
        workspace: Path,
        **kwargs: Any,
    ) -> Any:
        try:
            return self.run_synthesis_refresh(args, prompt, run_root, workspace, **kwargs)
        except RunValidationError as exc:
            raise SystemExit(exc.code) from exc
