#!/usr/bin/env bash
# Double-click this file in macOS Finder to:
#   1) Run targeted Python regression tests covering the pre-deploy fixes
#   2) Build, bundle (OrcaConversation with pcrPatchMessages), and sign Parallel Codex.app (Release)
#   3) Safely back up state, deploy, and restart local pcrd (aborting if live Agents are running)
#   4) Atomically install signed Parallel Codex.app into /Applications and launch it
#   5) Capture a live health & signing snapshot to .build/pcr-verify-logs/install-latest/
#
# Pass --force on the command line only if you explicitly want deploy-pcrd-dev.sh
# to bypass the live-Agent / leftover-DB safety guard.

set -u

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SCRIPT_DIR" || exit 1

DEPLOY_ARGS=()
for arg in "$@"; do
  case "$arg" in
    --force) DEPLOY_ARGS+=("--force") ;;
    *)
      printf 'Unknown argument: %s\n' "$arg" >&2
      exit 2
      ;;
  esac
done

# Finder double-click starts a minimal environment; add common macOS dev paths.
for extra_path in \
  /opt/homebrew/bin \
  /opt/homebrew/sbin \
  /usr/local/bin \
  "$HOME/.local/bin" \
  "$HOME/.cargo/bin" \
  "$HOME/.nvm/current/bin"
do
  if [ -d "$extra_path" ]; then
    case ":$PATH:" in
      *":$extra_path:"*) ;;
      *) PATH="$extra_path:$PATH" ;;
    esac
  fi
done
export PATH

# Finder double-click omits shell proxy env vars; adopt macOS system HTTP/HTTPS proxy if configured.
if [ -z "${https_proxy:-}${HTTPS_PROXY:-}" ] && command -v scutil >/dev/null 2>&1; then
  proxy_info=$(scutil --proxy 2>/dev/null || true)
  if printf '%s\n' "$proxy_info" | grep -q 'HTTPSEnable : 1'; then
    hp=$(printf '%s\n' "$proxy_info" | awk '/HTTPSProxy :/ {print $3; exit}')
    hport=$(printf '%s\n' "$proxy_info" | awk '/HTTPSPort :/ {print $3; exit}')
    if [ -n "$hp" ] && [ -n "$hport" ]; then
      export https_proxy="http://$hp:$hport"
      export HTTPS_PROXY="$https_proxy"
    fi
  fi
  if printf '%s\n' "$proxy_info" | grep -q 'HTTPEnable : 1'; then
    p=$(printf '%s\n' "$proxy_info" | awk '/HTTPProxy :/ {print $3; exit}')
    port=$(printf '%s\n' "$proxy_info" | awk '/HTTPPort :/ {print $3; exit}')
    if [ -n "$p" ] && [ -n "$port" ]; then
      export http_proxy="http://$p:$port"
      export HTTP_PROXY="$http_proxy"
    fi
  fi
fi

LOG_BASE="$SCRIPT_DIR/.build/pcr-verify-logs"
LATEST_DIR="$LOG_BASE/install-latest"
STAMP=$(date +"%Y%m%d-%H%M%S")

mkdir -p "$LOG_BASE"
if [ -d "$LATEST_DIR" ]; then
  mv "$LATEST_DIR" "$LOG_BASE/install-archive-$STAMP" 2>/dev/null || rm -rf "$LATEST_DIR"
fi
mkdir -p "$LATEST_DIR"

SUMMARY_FILE="$LATEST_DIR/summary.txt"
ALL_LOG="$LATEST_DIR/all.log"

log_both() {
  printf '%s\n' "$1" | tee -a "$SUMMARY_FILE" "$ALL_LOG"
}

ROOT_PY=""
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  ROOT_PY="$SCRIPT_DIR/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  ROOT_PY=$(command -v python3)
fi

DIST_APP="$SCRIPT_DIR/apps/macos/dist/Parallel Codex.app"
INSTALLED_APP="/Applications/Parallel Codex.app"
PLIST="$HOME/Library/LaunchAgents/com.parallelcodexrunner.pcrd.plist"

log_both "================================================================"
log_both "Parallel Codex 本机部署与 macOS 签名安装 ($STAMP)"
log_both "Repo: $SCRIPT_DIR"
log_both "================================================================"
{
  printf 'Date:        %s\n' "$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
  printf 'Host:        %s (%s)\n' "$(uname -s)" "$(uname -m)"
  if command -v sw_vers >/dev/null 2>&1; then
    printf 'macOS:       %s %s\n' "$(sw_vers -productVersion)" "$(sw_vers -buildVersion)"
  fi
  printf 'Root Python: %s\n' "${ROOT_PY:-MISSING}"
  printf 'swift:       %s\n' "$(command -v swift >/dev/null 2>&1 && swift --version 2>&1 | head -n 1 || echo MISSING)"
  printf 'node:        %s\n' "$(command -v node >/dev/null 2>&1 && node -v 2>&1 || echo MISSING)"
  printf 'npm:         %s\n' "$(command -v npm >/dev/null 2>&1 && npm -v 2>&1 || echo MISSING)"
  printf '\n'
} | tee -a "$SUMMARY_FILE" "$ALL_LOG"

OVERALL_FAILED=0
LAST_STAGE_RC=0
RESULTS_LINES=""

run_stage() {
  stage_id="$1"
  stage_title="$2"
  stage_log="$LATEST_DIR/${stage_id}.log"
  shift 2

  printf '\n' | tee -a "$ALL_LOG"
  printf '>>> [%s] %s\n' "$stage_id" "$stage_title" | tee -a "$ALL_LOG"
  start_ts=$(date +%s)

  # Run stage in a subshell NOT inside an `if` condition so `set -euo pipefail`
  # inside stage functions always aborts on the very first failing command.
  (
    "$@"
  ) 2>&1 | tee "$stage_log" | tee -a "$ALL_LOG"
  rc=${PIPESTATUS[0]}
  LAST_STAGE_RC=$rc

  end_ts=$(date +%s)
  elapsed=$((end_ts - start_ts))

  if [ "$rc" -eq 0 ]; then
    status="PASS"
  else
    status="FAIL (exit=$rc)"
    OVERALL_FAILED=1
  fi

  line=$(printf '%-22s | %-15s | %4ss | %s' "$stage_id" "$status" "$elapsed" "$stage_title")
  RESULTS_LINES="${RESULTS_LINES}${line}
"
  printf '<<< [%s] %s (%ss)\n' "$stage_id" "$status" "$elapsed" | tee -a "$ALL_LOG"
}

# Stage 1: Verify post-audit Python runtime & protocol fixes before touching live state
verify_python_post_audit() {
  set -euo pipefail
  [ -n "$ROOT_PY" ] || { printf 'Missing Python interpreter\n' >&2; return 1; }
  PYTHONPATH="$SCRIPT_DIR/src:$SCRIPT_DIR" "$ROOT_PY" "$SCRIPT_DIR/scripts/generate_conversation_protocol.py" --check
  PYTHONPATH="$SCRIPT_DIR/src:$SCRIPT_DIR" "$ROOT_PY" -m pytest \
    "$SCRIPT_DIR/tests/test_phase1_state_db_and_events.py" \
    "$SCRIPT_DIR/tests/test_remote.py" \
    "$SCRIPT_DIR/tests/test_history_schema_upgrade.py" \
    "$SCRIPT_DIR/tests/test_durable_prompt_handoff.py" \
    -v --tb=short
}

# Stage 2: Build, sign, and smoke-test Parallel Codex.app BEFORE touching pcrd or /Applications
build_and_sign_macos() {
  set -euo pipefail
  CONFIGURATION=release zsh "$SCRIPT_DIR/apps/macos/scripts/build-app.sh"
  [ -d "$DIST_APP" ] || { printf 'Built app bundle missing: %s\n' "$DIST_APP" >&2; return 1; }
  codesign --verify --deep --strict --verbose=2 "$DIST_APP"
  if ! grep -q "pcrPatchMessages" "$DIST_APP/Contents/Resources/OrcaConversation/app.js"; then
    printf 'Built app bundle is missing pcrPatchMessages in OrcaConversation/app.js\n' >&2
    return 1
  fi
  printf 'Verified pcrPatchMessages in %s\n' "$DIST_APP/Contents/Resources/OrcaConversation/app.js"
  # Run headless resource smoke test with a 15s watchdog
  "$DIST_APP/Contents/MacOS/Parallel Codex" --pcr-resource-smoke-test &
  smoke_pid=$!
  ticks=0
  while kill -0 "$smoke_pid" 2>/dev/null; do
    if [ "$ticks" -ge 150 ]; then
      kill "$smoke_pid" 2>/dev/null || true
      wait "$smoke_pid" 2>/dev/null || true
      printf 'Resource smoke test timed out after 15s\n' >&2
      return 1
    fi
    sleep 0.1
    ticks=$((ticks + 1))
  done
  wait "$smoke_pid"
  printf 'Headless resource smoke test PASSED\n'
}

# Stage 3: Safely deploy & restart local pcrd
deploy_local_pcrd() {
  set -euo pipefail
  if [ "${#DEPLOY_ARGS[@]}" -gt 0 ]; then
    zsh "$SCRIPT_DIR/scripts/deploy-pcrd-dev.sh" --allow-idle-workers "${DEPLOY_ARGS[@]}"
  else
    zsh "$SCRIPT_DIR/scripts/deploy-pcrd-dev.sh" --allow-idle-workers
  fi
}

# Stage 4: Atomically install signed Parallel Codex.app to /Applications and launch it
install_and_launch_macos() {
  set -euo pipefail
  [ -d "$DIST_APP" ] || { printf 'Built app missing: %s\n' "$DIST_APP" >&2; return 1; }

  # Gracefully quit existing Parallel Codex UI app (never touches pcrd or Codex workers)
  if pgrep -f "/Applications/Parallel Codex.app/Contents/MacOS/Parallel Codex" >/dev/null 2>&1; then
    printf 'Quitting running Parallel Codex UI app...\n'
    osascript -e 'tell application id "com.parallelcodexrunner.mac" to quit' 2>/dev/null || true
    waited=0
    while pgrep -f "/Applications/Parallel Codex.app/Contents/MacOS/Parallel Codex" >/dev/null 2>&1; do
      if [ "$waited" -ge 80 ]; then
        printf 'UI app did not exit after 8s; sending SIGTERM to UI process only...\n'
        pkill -TERM -f "/Applications/Parallel Codex.app/Contents/MacOS/Parallel Codex" 2>/dev/null || true
        sleep 1
        break
      fi
      sleep 0.1
      waited=$((waited + 1))
    done
  fi

  STAGING_APP="/Applications/.Parallel Codex.app.staging.$STAMP"
  PREV_APP="/Applications/.Parallel Codex.app.prev.$STAMP"
  rm -rf "$STAGING_APP" "$PREV_APP"

  printf 'Staging %s -> %s\n' "$DIST_APP" "$STAGING_APP"
  ditto "$DIST_APP" "$STAGING_APP"
  xattr -dr com.apple.quarantine "$STAGING_APP" 2>/dev/null || true
  codesign --verify --deep --strict "$STAGING_APP"

  if [ -e "$INSTALLED_APP" ]; then
    mv "$INSTALLED_APP" "$PREV_APP"
  fi
  if ! mv "$STAGING_APP" "$INSTALLED_APP"; then
    printf 'Install swap failed; restoring previous app...\n' >&2
    if [ -e "$PREV_APP" ]; then
      mv "$PREV_APP" "$INSTALLED_APP" || true
    fi
    rm -rf "$STAGING_APP"
    return 1
  fi

  if ! codesign --verify --deep --strict --verbose=2 "$INSTALLED_APP"; then
    printf 'Installed bundle failed codesign verification; rolling back...\n' >&2
    rm -rf "$INSTALLED_APP"
    if [ -e "$PREV_APP" ]; then
      mv "$PREV_APP" "$INSTALLED_APP" || true
    fi
    return 1
  fi
  rm -rf "$PREV_APP"

  printf 'Launching %s...\n' "$INSTALLED_APP"
  open -a "$INSTALLED_APP"
  sleep 2
  pgrep -fl "/Applications/Parallel Codex.app/Contents/MacOS/Parallel Codex" || true
}

# Stage 5: Live health & signing snapshot
capture_health_snapshot() {
  set -euo pipefail
  printf '=== Installed macOS App ===\n'
  /usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$INSTALLED_APP/Contents/Info.plist"
  printf 'Version: %s (%s)\n' \
    "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$INSTALLED_APP/Contents/Info.plist")" \
    "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$INSTALLED_APP/Contents/Info.plist")"
  codesign -dv --verbose=4 "$INSTALLED_APP" 2>&1 | grep -E '^(Identifier|Authority|Timestamp|TeamIdentifier|Signature|Info\.plist)=' || true
  if grep -q "pcrPatchMessages" "$INSTALLED_APP/Contents/Resources/OrcaConversation/app.js"; then
    printf 'OrcaConversation pcrPatchMessages: PRESENT\n'
  else
    printf 'OrcaConversation pcrPatchMessages: MISSING\n' >&2
    return 1
  fi

  printf '\n=== Local pcrd Health & Capabilities ===\n'
  RUNTIME_PYTHON=$(/usr/libexec/PlistBuddy -c "Print :ProgramArguments:0" "$PLIST" 2>/dev/null || true)
  STATE_DIR=""
  idx=1
  while arg=$(/usr/libexec/PlistBuddy -c "Print :ProgramArguments:$idx" "$PLIST" 2>/dev/null); do
    if [ "$arg" = "--state-dir" ]; then
      STATE_DIR=$(/usr/libexec/PlistBuddy -c "Print :ProgramArguments:$((idx + 1))" "$PLIST" 2>/dev/null || true)
      break
    elif [[ "$arg" == --state-dir=* ]]; then
      STATE_DIR=${arg#--state-dir=}
      break
    fi
    idx=$((idx + 1))
  done
  if [ -z "$STATE_DIR" ]; then
    STATE_DIR="$HOME/Library/Application Support/parallel-codex-runner/remote"
  fi
  if [ -n "$RUNTIME_PYTHON" ]; then
    printf 'Runtime Python: %s\n' "$RUNTIME_PYTHON"
    "$RUNTIME_PYTHON" -I -m parallel_codex_runner_core.remote.daemon --state-dir "$STATE_DIR" status
    printf '\n--- system.capabilities ---\n'
    "$RUNTIME_PYTHON" -I -m parallel_codex_runner_core.remote.daemon --state-dir "$STATE_DIR" call system.capabilities \
      | "$RUNTIME_PYTHON" -I -c '
import json, sys
cap = json.load(sys.stdin)
summary = {
    "daemon_version": cap.get("daemon_version"),
    "compatible": cap.get("compatible"),
    "supports_event_stream": cap.get("supports_event_stream"),
    "has_events_subscribe": "events.subscribe" in (cap.get("actions") or []),
    "has_events_since": "events.since" in (cap.get("actions") or []),
    "command_receipt_store_id": cap.get("command_receipt_store_id"),
    "action_count": len(cap.get("actions") or []),
}
print(json.dumps(summary, indent=2, ensure_ascii=False))
'
  else
    printf 'Could not read runtime Python from %s\n' "$PLIST" >&2
    return 1
  fi
}

# Execute pipeline in safe fail-fast order: test -> build & sign -> deploy pcrd -> install & launch -> health snapshot
run_stage "01-post-audit-python" "Post-Audit Python Regression (state_db + remote)" verify_python_post_audit
if [ "$LAST_STAGE_RC" -eq 0 ]; then
  run_stage "02-build-sign-macos" "Build, Bundle Orca, Sign & Smoke-Test macOS App" build_and_sign_macos
  if [ "$LAST_STAGE_RC" -eq 0 ]; then
    run_stage "03-deploy-pcrd" "Backup State, Deploy & Restart Local pcrd" deploy_local_pcrd
    if [ "$LAST_STAGE_RC" -eq 0 ]; then
      run_stage "04-install-macos" "Install Signed App to /Applications & Launch" install_and_launch_macos
      if [ "$LAST_STAGE_RC" -eq 0 ]; then
        run_stage "05-health-snapshot" "Verify Live pcrd + Installed App Health" capture_health_snapshot
      fi
    fi
  fi
fi

# Final summary
{
  printf '\n================================================================\n'
  printf '安装汇总 / Install Summary\n'
  printf '================================================================\n'
  printf '%s' "$RESULTS_LINES"
  printf '================================================================\n'
  if [ "$OVERALL_FAILED" -eq 0 ]; then
    printf 'OVERALL: BUILD, SIGN, DEPLOY & INSTALL SUCCEEDED\n'
  else
    printf 'OVERALL: STOPPED WITH FAILURE (see per-stage logs below)\n'
  fi
} | tee -a "$SUMMARY_FILE" "$ALL_LOG"

for stage_log in "$LATEST_DIR"/0*.log; do
  [ -f "$stage_log" ] || continue
  base=$(basename "$stage_log" .log)
  case "$RESULTS_LINES" in
    *"$base"*"FAIL"*)
      {
        printf '\n--- TAIL OF %s.log (last 80 lines) ---\n' "$base"
        tail -n 80 "$stage_log"
      } >> "$SUMMARY_FILE"
      ;;
  esac
done

date -u +"%Y-%m-%dT%H:%M:%SZ" > "$LATEST_DIR/DONE"

printf '\n================================================================\n'
if [ "$OVERALL_FAILED" -eq 0 ]; then
  printf '部署与安装全部完成！Parallel Codex.app 已启动。\n'
else
  printf '执行在某个安全检查或构建步骤停止（未破坏现有安装）。\n'
fi
printf '完整日志已保存至:\n  %s\n' "$LATEST_DIR"
printf '回到对话里直接回复「安装完了」即可，我会直接读取日志核对并陪你做 1s/10s 真机验收。\n'
printf '================================================================\n\n'

if [ -t 0 ]; then
  read -r -n 1 -p "按任意键关闭此终端窗口..." _ || true
  printf '\n'
fi

exit "$OVERALL_FAILED"
