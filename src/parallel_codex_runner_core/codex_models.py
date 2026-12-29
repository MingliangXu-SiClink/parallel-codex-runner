from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Mapping

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - exercised on Python 3.10
    import tomli as tomllib


FALLBACK_REASONING_EFFORTS: tuple[str, ...] = (
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
    "ultra",
)

FastSetting = bool | Literal["ultrafast"]


def normalize_fast(value: object) -> FastSetting:
    if isinstance(value, bool):
        return value
    name = str(value if value is not None else "").strip().lower()
    if name == "ultrafast":
        return "ultrafast"
    if name in {"on", "fast", "priority", "true", "yes", "1"}:
        return True
    if name in {"off", "standard", "default", "false", "no", "0", "", "auto", "automatic", "none", "inherit", "same", "candidate", "clear"}:
        return False
    raise ValueError("Speed must be Standard, Fast, or Ultrafast")


def fast_mode_name(value: object) -> str:
    speed = normalize_fast(value)
    return "ultrafast" if speed == "ultrafast" else "on" if speed else "off"


def service_tier(value: object) -> str:
    return {"off": "default", "on": "priority", "ultrafast": "ultrafast"}[fast_mode_name(value)]


def read_fast(record: Mapping[str, Any], prefix: str = "") -> FastSetting:
    return normalize_fast(record.get(prefix + "fast_mode", record.get(prefix + "fast")))


def fast_fields(value: object, prefix: str = "") -> dict[str, Any]:
    mode = fast_mode_name(value)
    return {prefix + "fast": mode != "off", prefix + "fast_mode": mode}


def advertised_service_tiers(record: Mapping[str, Any]) -> tuple[str, ...]:
    tiers = record.get("service_tiers", record.get("serviceTiers"))
    if not isinstance(tiers, list):
        tiers = record.get("additional_speed_tiers", record.get("additionalSpeedTiers"))
    if not isinstance(tiers, list):
        return ("default", "priority")
    tier_ids = (item.get("id") if isinstance(item, dict) else item for item in tiers)
    values = {value for value in tier_ids if isinstance(value, str)}
    result = ["default"]
    if values.intersection({"priority", "fast"}):
        result.append("priority")
    if "ultrafast" in values:
        result.append("ultrafast")
    return tuple(result)


@dataclass(frozen=True)
class CodexModelInfo:
    slug: str
    default_effort: str | None
    supported_efforts: tuple[str, ...]
    visible: bool = True
    context_window: int | None = None
    service_tiers: tuple[str, ...] = ("default", "priority")
    is_default: bool = False


@dataclass(frozen=True)
class CodexModelRegistry:
    models: dict[str, CodexModelInfo]
    configured_model: str | None = None
    configured_effort: str | None = None
    configured_service_tier: str | None = None
    catalog_revision: int = 0

    @classmethod
    def load(
        cls, codex_home: Path, *, model_cache_path: Path | None = None,
    ) -> "CodexModelRegistry":
        codex_home = codex_home.expanduser()
        try:
            payload = json.loads((model_cache_path or codex_home / "models_cache.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {}
        models = _load_model_info(payload)
        revision = payload.get("catalog_revision", 0) if isinstance(payload, dict) else 0
        configured_model, configured_effort, configured_service_tier = (
            _load_config_defaults(codex_home / "config.toml")
        )
        return cls(
            models=models,
            configured_model=configured_model,
            configured_effort=configured_effort,
            configured_service_tier=configured_service_tier,
            catalog_revision=revision if type(revision) is int and revision >= 0 else 0,
        )

    def effective_model(self, model: str | None) -> str | None:
        return (_normalized_text(model) or self.configured_model
                or next((m.slug for m in self.models.values() if m.visible and m.is_default), None)
                or next((m.slug for m in self.models.values() if m.visible), None))

    def model_info(self, model: str | None) -> CodexModelInfo | None:
        effective_model = self.effective_model(model)
        return self.models.get(effective_model) if effective_model else None

    def concrete_selection(self, model: str | None, effort: str | None, fast: object) -> tuple[str, str]:
        selected = self.effective_model(model)
        if not selected:
            raise ValueError("Choose an available Codex model before starting the Agent")
        if normalize_fast(fast) == "ultrafast":
            info = self.model_info(selected)
            if info is None or "ultrafast" not in info.service_tiers:
                raise ValueError(f"Ultrafast is not available for model {selected!r}")
        return selected, self.resolve_effort(selected, effort) or "medium"

    def model_options(self, current_model: str | None) -> list[tuple[str, str]]:
        options: list[tuple[str, str]] = []
        seen: set[str] = set()
        for info in self.models.values():
            if info.visible and info.slug not in seen:
                options.append((info.slug, info.slug))
                seen.add(info.slug)
        current = _normalized_text(current_model)
        if current and current not in seen:
            options.append((current, current))
        return options or [("Select model", "")]

    def speed_options(self, model: str | None) -> list[tuple[str, str]]:
        info = self.model_info(model)
        tiers = info.service_tiers if info else ("default", "priority")
        return [(label, mode) for tier, label, mode in (
            ("default", "Standard", "off"), ("priority", "Fast", "on"),
            ("ultrafast", "Ultrafast", "ultrafast")) if tier in tiers]

    def model_display(self, model: str | None) -> str:
        requested = _normalized_text(model)
        if requested:
            return requested
        effective = self.effective_model(None)
        return effective or "Select model"

    def supported_efforts(self, model: str | None) -> tuple[str, ...]:
        info = self.model_info(model)
        if info is not None and info.supported_efforts:
            return info.supported_efforts

        observed = {
            effort
            for candidate in self.models.values()
            for effort in candidate.supported_efforts
        }
        if not observed:
            return FALLBACK_REASONING_EFFORTS
        ordered = [effort for effort in FALLBACK_REASONING_EFFORTS if effort in observed]
        ordered.extend(sorted(observed.difference(ordered)))
        return tuple(ordered)

    def validate_effort(self, model: str | None, effort: str | None) -> None:
        requested = _normalized_effort(effort)
        if not requested:
            return
        info = self.model_info(model)
        if (
            info is not None
            and info.supported_efforts
            and requested not in info.supported_efforts
        ):
            allowed = ", ".join(info.supported_efforts)
            raise ValueError(
                f"effort {requested!r} is not supported by model {info.slug!r}; "
                f"choose one of: {allowed}"
            )

    def resolve_effort(self, model: str | None, effort: str | None) -> str | None:
        requested = _normalized_effort(effort)
        if requested:
            self.validate_effort(model, requested)
            return requested

        info = self.model_info(model)
        if info is not None and info.supported_efforts:
            if self.configured_effort in info.supported_efforts:
                return self.configured_effort
            if info.default_effort in info.supported_efforts:
                return info.default_effort
            return info.supported_efforts[0]
        return self.configured_effort or "medium"

    def effort_options(
        self,
        model: str | None,
        current_effort: str | None,
    ) -> list[tuple[str, str]]:
        options: list[tuple[str, str]] = []
        seen: set[str] = set()
        for effort in self.supported_efforts(model):
            if effort not in seen:
                options.append((effort, effort))
                seen.add(effort)
        current = _normalized_effort(current_effort)
        info = self.model_info(model)
        if (
            current
            and current not in seen
            and (info is None or not info.supported_efforts)
        ):
            options.append((current, current))
        return options

    def effort_display(self, model: str | None, effort: str | None) -> str:
        requested = _normalized_effort(effort)
        if requested:
            return requested
        resolved = self.resolve_effort(model, None)
        return resolved or "medium"

    def effort_is_supported(self, model: str | None, effort: str | None) -> bool:
        try:
            self.validate_effort(model, effort)
        except ValueError:
            return False
        return True


def _normalized_text(value: Any) -> str | None:
    normalized = str(value or "").strip()
    return None if normalized.lower() in {"", "auto", "automatic", "default", "inherit", "clear"} else normalized


def _normalized_effort(value: Any) -> str | None:
    normalized = _normalized_text(value)
    return normalized.lower() if normalized else None


def _load_model_info(payload: Any) -> dict[str, CodexModelInfo]:
    records = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(records, list):
        return {}

    models: dict[str, CodexModelInfo] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        slug = str(record.get("slug") or "").strip()
        if not slug:
            continue
        efforts: list[str] = []
        levels = record.get("supported_reasoning_levels")
        if not isinstance(levels, list):
            levels = record.get("supported_reasoning_efforts")
        if isinstance(levels, list):
            for level in levels:
                raw_effort = level.get("effort") if isinstance(level, dict) else level
                effort = _normalized_effort(raw_effort)
                if effort and effort not in efforts:
                    efforts.append(effort)
        window = record.get("context_window")
        models[slug] = CodexModelInfo(
            slug=slug,
            default_effort=_normalized_effort(
                record.get("default_reasoning_level")
                or record.get("default_reasoning_effort")
            ),
            supported_efforts=tuple(efforts),
            visible=record.get("visibility") != "hide",
            context_window=window if type(window) is int and window > 0 else None,
            service_tiers=advertised_service_tiers(record),
            is_default=record.get("is_default") is True,
        )
    return models


def _load_config_defaults(
    path: Path,
) -> tuple[str | None, str | None, str | None]:
    try:
        path = path.resolve()
        for _ in range(2):
            identity = _config_identity(path.stat())
            try:
                defaults = _read_config_defaults(path, identity)
            except _ConfigChanged:
                continue
            if _config_identity(path.stat()) == identity:
                return defaults
    except (OSError, tomllib.TOMLDecodeError):
        pass
    return None, None, None


def _config_identity(stat: os.stat_result) -> tuple[int, int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


class _ConfigChanged(Exception):
    pass


@lru_cache(maxsize=16)
def _read_config_defaults(
    path: Path, identity: tuple[int, int, int, int, int],
) -> tuple[str | None, str | None, str | None]:
    # Cache only an unchanged file's immutable defaults, not model validation.
    with path.open("rb") as config_file:
        if _config_identity(os.fstat(config_file.fileno())) != identity:
            raise _ConfigChanged
        payload = tomllib.load(config_file)
        if _config_identity(os.fstat(config_file.fileno())) != identity:
            raise _ConfigChanged
    if not isinstance(payload, dict):
        return None, None, None
    return (
        _normalized_text(payload.get("model")),
        _normalized_effort(payload.get("model_reasoning_effort")),
        _normalized_text(payload.get("service_tier")),
    )
