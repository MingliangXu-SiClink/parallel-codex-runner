from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit, urlunsplit
from urllib.request import getproxies

from .codex_app_server_client import (
    CodexAppServerClosedError,
    CodexAppServerProtocolError,
    CodexAppServerRpcError,
    CodexAppServerTimeoutError,
    SyncCodexAppServerClient,
)
from .codex_models import FastSetting, service_tier


CODEX_MULTI_AGENT_MIN_WAIT_TIMEOUT_MS = 10_000
CODEX_ISOLATED_AGENT_MEMORY_CONFIG = "features.memories=false"
CODEX_AGENTS_ENABLED_CONFIG = "agents.enabled"
CODEX_MULTI_AGENT_FEATURE_CONFIG = "features.multi_agent"
CODEX_MULTI_AGENT_V2_ENABLED_CONFIG = "features.multi_agent_v2.enabled"
CODEX_FAST_MODE_CONFIG = "features.fast_mode=true"


def codex_search_directories(home: Path | None = None) -> tuple[Path, ...]:
    home = (home or Path.home()).expanduser()
    directories = [
        home / ".local" / "bin",
        home / "miniconda3" / "bin",
        home / "anaconda3" / "bin",
        home / ".volta" / "bin",
        home / ".asdf" / "shims",
        home / ".pyenv" / "shims",
        home / ".local" / "share" / "mise" / "shims",
        home / ".mise" / "shims",
        home / ".fnm" / "current" / "bin",
    ]
    versioned_patterns = (
        (home / ".nvm" / "versions" / "node", "*/bin"),
        (home / ".fnm" / "node-versions", "*/installation/bin"),
        (
            home / ".local" / "share" / "fnm" / "node-versions",
            "*/installation/bin",
        ),
    )
    for root, pattern in versioned_patterns:
        matches = sorted(root.glob(pattern), reverse=True)
        directories.extend(path for path in matches if path.is_dir())
    directories.extend(
        [
            Path("/opt/homebrew/bin"),
            Path("/usr/local/bin"),
            Path("/Applications/ChatGPT.app/Contents/Resources"),
            Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS"),
            Path("/Applications/Codex.app/Contents/Resources"),
        ]
    )
    return tuple(dict.fromkeys(directories))


def resolve_codex_executable(
    codex_bin: str,
    *,
    home: Path | None = None,
    search_path: str | None = None,
) -> str:
    value = str(codex_bin or "codex").strip() or "codex"
    if os.sep in value or (os.altsep and os.altsep in value):
        return str(Path(value).expanduser())
    if shutil.which(value, path=search_path):
        return value
    if value != "codex":
        return value

    for directory in codex_search_directories(home):
        candidate = directory / "codex"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return value


def codex_process_environment(
    executable: str,
    base: Dict[str, str] | None = None,
    *,
    home: Path | None = None,
) -> Dict[str, str]:
    env = dict(os.environ if base is None else base)
    paths: list[str] = []
    executable_path = Path(executable).expanduser()
    if executable_path.parent != Path("."):
        paths.append(str(executable_path.parent.resolve()))
    paths.extend(str(path) for path in codex_search_directories(home))
    paths.extend(filter(None, env.get("PATH", "").split(os.pathsep)))
    env["PATH"] = os.pathsep.join(dict.fromkeys(paths))
    _inherit_macos_proxy(env)
    return env


def _inherit_macos_proxy(env: Dict[str, str]) -> None:
    if sys.platform != "darwin":
        return
    # LaunchAgents do not inherit shell exports. Preserve explicit overrides,
    # including empty values used to disable a proxy.
    if any(key in env for key in (
        "http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"
    )):
        return
    proxies = getproxies()
    for scheme in ("http", "https"):
        if proxies.get(scheme):
            env[f"{scheme}_proxy"] = proxies[scheme]
    if proxies.get("socks"):
        socks = urlsplit(proxies["socks"])
        # macOS's urllib adapter labels the system SOCKS proxy as HTTP.
        env["all_proxy"] = urlunsplit(socks._replace(scheme="socks5")) if socks.scheme == "http" else proxies["socks"]
    if any(key in env for key in ("http_proxy", "https_proxy", "all_proxy")):
        if "no_proxy" not in env and "NO_PROXY" not in env:
            env["no_proxy"] = proxies.get("no") or "localhost,127.0.0.1,::1"


def format_fast_mode(value: FastSetting | None, configured_service_tier: str | None = None) -> str:
    return {"default": "STANDARD", "priority": "FAST", "ultrafast": "ULTRAFAST"}[service_tier(value)]


def _warn(message: str, *args: object) -> None:
    # Module-local stdlib logger: no import of ``app`` (circular) and no
    # dependency on the process-global loguru configuration.
    import logging

    try:
        text = message.format(*args) if args else message
    except Exception:  # noqa: BLE001 - warnings must never raise
        text = " ".join([message, *(repr(arg) for arg in args)])
    logging.getLogger(__name__).warning("%s", text)


def read_codex_help(codex_bin: str, args: Sequence[str], label: str) -> str:
    executable = resolve_codex_executable(codex_bin)
    try:
        completed = subprocess.run(
            [executable, *args],
            env=codex_process_environment(executable),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=15,
            check=False,
        )
    except FileNotFoundError as exc:
        raise SystemExit(f"找不到 codex 命令：{codex_bin!r}。请确认 Codex CLI 已安装且在 PATH 中。") from exc
    except subprocess.TimeoutExpired as exc:
        raise SystemExit(f"执行 `{label}` 超时。") from exc
    help_text = completed.stdout or ""
    if completed.returncode not in (0, None):
        _warn("`{}` returned code {}", label, completed.returncode)
    return help_text


def read_codex_exec_help(codex_bin: str) -> str:
    return read_codex_help(codex_bin, ["exec", "--help"], "codex exec --help")


def read_codex_exec_resume_help(codex_bin: str) -> str:
    help_text = read_codex_help(codex_bin, ["exec", "resume", "--help"], "codex exec resume --help")
    if "Usage:" not in help_text or "resume" not in help_text.lower():
        raise SystemExit("当前 Codex CLI 不支持 `codex exec resume`；请升级 Codex CLI 后再使用 --resume。")
    return help_text


def flag_supported(help_text: str, flag: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", help_text) is not None


def short_flag_supported(help_text: str, flag: str) -> bool:
    return any(token in help_text for token in (f"{flag},", f"{flag} ", f"{flag}\t"))


def read_effective_codex_developer_instructions(
    codex_bin: str,
    codex_home: Path,
    workspace: Path,
    timeout: float = 15.0,
) -> Optional[str]:
    """Ask Codex to resolve its effective developer instructions for a workspace."""
    codex_home = codex_home.expanduser().resolve()
    workspace = workspace.expanduser().resolve()
    executable = resolve_codex_executable(codex_bin)
    env = codex_process_environment(executable)
    env["CODEX_HOME"] = str(codex_home)
    # One Popen + stdout demuxer + stderr drain (popen_factory is resolved here,
    # so a patched subprocess.Popen applies).
    client = SyncCodexAppServerClient(
        [executable, "app-server", "--stdio"],
        cwd=str(workspace),
        env=env,
        popen_factory=subprocess.Popen,
        terminate_timeout=1.0,
        join_timeout=0.2,
    )
    try:
        client.start()
    except (OSError, ValueError) as exc:
        raise RuntimeError(
            "cannot start Codex app-server to preserve developer instructions: "
            f"{exc}"
        ) from exc

    deadline = time.monotonic() + max(0.1, float(timeout))

    def failure(message: str, *, settle: float = 0.0) -> RuntimeError:
        detail = client.drain_stderr(settle=settle)[-2000:].strip()
        suffix = f": {detail}" if detail else ""
        return RuntimeError(
            f"{message}{suffix}. Upgrade Codex CLI or retry PCR."
        )

    def call(invoke: Any, rejected: str) -> Dict[str, Any]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise failure("Codex app-server config resolution timed out")
        try:
            result = invoke(remaining)
        except CodexAppServerTimeoutError as exc:
            raise failure("Codex app-server config resolution timed out") from exc
        except CodexAppServerRpcError as exc:
            raise failure(f"{rejected} ({exc.error})") from exc
        except CodexAppServerProtocolError as exc:
            if exc.kind == "malformed":
                raise failure("Codex app-server returned malformed JSON") from exc
            if exc.kind == "invalid_message":
                raise failure("Codex app-server returned an invalid JSON message") from exc
            raise failure("Codex app-server returned an invalid response") from exc
        except CodexAppServerClosedError as exc:
            if exc.reason == "input":
                raise failure("Codex app-server closed during config resolution", settle=0.2) from exc
            raise failure("Codex app-server exited before resolving config", settle=0.2) from exc
        if not isinstance(result, dict):
            raise failure("Codex app-server returned an invalid response")
        return result

    try:
        call(
            lambda remaining: client.initialize(
                client_info={
                    "name": "parallel_codex_runner",
                    "title": "Parallel Codex Runner",
                    "version": "0.1.7",
                },
                timeout=remaining,
            ),
            "Codex app-server initialization failed",
        )
        result = call(
            lambda remaining: client.request(
                "config/read",
                {"includeLayers": False, "cwd": str(workspace)},
                timeout=remaining,
            ),
            "Codex app-server rejected config/read",
        )
        config = result.get("config")
        if not isinstance(config, dict):
            raise failure("Codex app-server config/read omitted config")
        value = config.get("developer_instructions")
        if value is not None and not isinstance(value, str):
            raise failure(
                "Codex app-server returned non-string developer_instructions"
            )
        return value
    finally:
        client.close()


def merge_codex_developer_instructions(
    existing_instructions: Optional[str],
    additional_instructions: Optional[str],
) -> Optional[str]:
    """Append PCR instructions without replacing Codex's effective guidance."""
    existing = existing_instructions
    additional = str(additional_instructions or "")
    if existing and additional.strip():
        return f"{existing}\n\n{additional}"
    return existing or (additional if additional.strip() else None)


def build_codex_command(
    codex_bin: str,
    help_text: str,
    final_message_path: Path,
    model: Optional[str] = None,
    effort: Optional[str] = None,
    resume_session_id: Optional[str] = None,
    developer_instructions: Optional[str] = None,
    subagents: Optional[bool] = None,
    subagents_limit: Optional[int] = None,
    fast: FastSetting | None = None,
) -> Tuple[List[str], Dict[str, bool]]:
    cmd: List[str] = [codex_bin, "exec"]
    if resume_session_id:
        cmd.append("resume")
    caps: Dict[str, bool] = {"resume": resume_session_id is not None}

    caps["json"] = flag_supported(help_text, "--json")
    if caps["json"]:
        cmd.append("--json")

    caps["output_last_message"] = flag_supported(help_text, "--output-last-message")
    if caps["output_last_message"]:
        cmd.extend(["--output-last-message", str(final_message_path)])

    model_flag = "--model" if flag_supported(help_text, "--model") else "-m" if short_flag_supported(help_text, "-m") else None
    caps["model"] = model_flag is not None
    if model:
        if caps["model"]:
            assert model_flag is not None
            cmd.extend([model_flag, model])
        else:
            _warn("当前 Codex CLI help 中未检测到 --model；忽略 --model {}", model)

    config_flag = (
        "--config"
        if flag_supported(help_text, "--config")
        else "-c"
        if short_flag_supported(help_text, "-c")
        else None
    )
    caps["config"] = config_flag is not None
    caps["effort"] = caps["config"]
    caps["fast"] = caps["config"]
    caps["developer_instructions"] = caps["config"]
    caps["multi_agent_wait_timeout"] = caps["config"]
    caps["subagents"] = caps["config"]
    caps["subagents_limit"] = caps["config"]
    caps["memories_disabled"] = caps["config"] or flag_supported(
        help_text,
        "--disable",
    )

    def append_config(value: str) -> None:
        assert config_flag is not None
        cmd.extend([config_flag, value])

    # Agent CODEX_HOMEs are temporary and do not inherit the user's memory
    # workspace. Consolidation would duplicate work in every candidate, and its
    # internal writer inherits PCR's project-workspace-only instructions.
    if config_flag is not None:
        append_config(CODEX_ISOLATED_AGENT_MEMORY_CONFIG)
    elif flag_supported(help_text, "--disable"):
        cmd.extend(["--disable", "memories"])

    if subagents is False:
        if config_flag is None:
            raise RuntimeError(
                "当前 Codex CLI 不支持 --config，无法可靠禁用嵌套 Agent。"
            )
        # A feature flag is only a default. Resumed sessions and model metadata
        # can still select a multi-agent backend unless agents.enabled is false.
        append_config(f"{CODEX_AGENTS_ENABLED_CONFIG}=false")
        append_config(f"{CODEX_MULTI_AGENT_FEATURE_CONFIG}=false")
        append_config(f"{CODEX_MULTI_AGENT_V2_ENABLED_CONFIG}=false")
    elif subagents is True:
        if config_flag is None:
            raise RuntimeError(
                "当前 Codex CLI 不支持 --config，无法设置嵌套 Agent 数量限制。"
            )
        if (
            isinstance(subagents_limit, bool)
            or not isinstance(subagents_limit, int)
            or subagents_limit <= 0
        ):
            raise ValueError("subagents_limit must be a positive integer")
        append_config(f"{CODEX_AGENTS_ENABLED_CONFIG}=true")
        append_config(f"{CODEX_MULTI_AGENT_FEATURE_CONFIG}=true")
        # This authoritative override also re-enables collaboration when a
        # resumed session previously recorded MultiAgentVersion::Disabled.
        append_config(f"{CODEX_MULTI_AGENT_V2_ENABLED_CONFIG}=true")
        append_config(f"agents.max_threads={subagents_limit}")
        # Codex V2 counts the root thread as one concurrency slot, while PCR's
        # setting counts only nested subagents.
        append_config(
            "features.multi_agent_v2.max_concurrent_threads_per_session="
            f"{subagents_limit + 1}"
        )

    if config_flag is not None and subagents is not False:
        # Keep the advertised wait_agent floor aligned with Codex's legal
        # minimum so generated calls do not request an invalid shorter wait.
        append_config(
            "features.multi_agent_v2.min_wait_timeout_ms="
            f"{CODEX_MULTI_AGENT_MIN_WAIT_TIMEOUT_MS}"
        )
    if effort:
        if caps["effort"]:
            assert config_flag is not None
            cmd.extend(
                [config_flag, f"model_reasoning_effort={json.dumps(effort)}"]
            )
        else:
            _warn(
                "当前 Codex CLI help 中未检测到 --config；忽略 --effort {}",
                effort,
            )

    if config_flag is not None:
        tier = service_tier(fast)
        if tier != "default":
            append_config(CODEX_FAST_MODE_CONFIG)
        append_config(f"service_tier={json.dumps(tier)}")
    elif fast is not None:
        raise RuntimeError("当前 Codex CLI 不支持 --config，无法设置 Fast 模式。")

    if developer_instructions and developer_instructions.strip():
        if config_flag is None:
            raise RuntimeError(
                "当前 Codex CLI 不支持 --config，无法安全注入 PCR developer instructions。"
            )
        cmd.extend(
            [
                config_flag,
                "developer_instructions="
                + json.dumps(developer_instructions, ensure_ascii=False),
            ]
        )

    caps["dangerously_bypass"] = flag_supported(help_text, "--dangerously-bypass-approvals-and-sandbox")
    caps["sandbox"] = flag_supported(help_text, "--sandbox")
    caps["ask_for_approval"] = flag_supported(help_text, "--ask-for-approval")
    caps["skip_git_repo_check"] = flag_supported(help_text, "--skip-git-repo-check")

    if caps["dangerously_bypass"]:
        cmd.append("--dangerously-bypass-approvals-and-sandbox")
    else:
        if caps["sandbox"]:
            cmd.extend(["--sandbox", "danger-full-access"])
        if caps["ask_for_approval"]:
            cmd.extend(["--ask-for-approval", "never"])

    if caps["skip_git_repo_check"]:
        cmd.append("--skip-git-repo-check")

    if resume_session_id:
        cmd.extend([resume_session_id, "-"])
    else:
        cmd.append("-")
    return cmd, caps
