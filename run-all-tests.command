#!/usr/bin/env bash
# Double-click this file in macOS Finder to run all verification suites
# (Protocol sync, Python pytest, pcr-relay server tests, macOS Swift tests,
# and Android Gradle unit + androidTest compile checks).
#
# Full logs and a concise summary are written to:
#   .build/pcr-verify-logs/latest/
# which is excluded from version control.

set -u

# A test launched from a running Agent must not inherit its live state and controls.
unset PCR_STATE_DB_PATH PCR_STATE_DB_DIR PCR_CODEX_AUTH_SOURCE PCR_AGENT_STOP_FILES PCR_CODEX_RESUME_LOCK
# A double-click runs offline fixtures. Opt-in probes and foreground tests
# belong in a deliberate invocation of the relevant client suite.
unset PCR_INTERACTIVE_QA_AUTHORIZED PCR_ISOLATED_PROVIDER_PROBE PCR_ISOLATED_PROVIDER_QUEUE_PROBE
unset PCR_READONLY_NAVIGATION_PROBE PCR_NAVIGATION_FIXTURE PCR_RECONNECT_FIXTURE
unset PCR_DICTATION_TEST_AUDIO_DIR PCR_DICTATION_TEST_APP

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SCRIPT_DIR" || exit 1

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

LOG_BASE="$SCRIPT_DIR/.build/pcr-verify-logs"
LATEST_DIR="$LOG_BASE/latest"
STAMP=$(date +"%Y%m%d-%H%M%S")

mkdir -p "$LOG_BASE" || exit 1
if [ -d "$LATEST_DIR" ]; then
  mv "$LATEST_DIR" "$LOG_BASE/archive-$STAMP-$$" || exit 1
fi
mkdir -p "$LATEST_DIR" || exit 1

SUMMARY_FILE="$LATEST_DIR/summary.txt"
ALL_LOG="$LATEST_DIR/all.log"

log_both() {
  printf '%s\n' "$1" | tee -a "$SUMMARY_FILE" "$ALL_LOG"
}

# Pick Python interpreters cleanly (prefer repo .venv).
ROOT_PY=""
if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  ROOT_PY="$SCRIPT_DIR/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  ROOT_PY=$(command -v python3)
fi

RELAY_PY=""
if [ -x "$SCRIPT_DIR/remote/server/.venv/bin/python" ]; then
  RELAY_PY="$SCRIPT_DIR/remote/server/.venv/bin/python"
elif [ -n "$ROOT_PY" ]; then
  RELAY_PY="$ROOT_PY"
fi

# Discover JDK 17 for Android Gradle (same logic as apps/android/scripts/build-app.sh).
if [ -z "${JAVA_HOME:-}" ]; then
  for candidate in \
    /opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home \
    /usr/local/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home \
    "/Applications/Android Studio.app/Contents/jbr/Contents/Home"
  do
    if [ -x "$candidate/bin/java" ]; then
      export JAVA_HOME="$candidate"
      break
    fi
  done
  if [ -z "${JAVA_HOME:-}" ] && command -v brew >/dev/null 2>&1; then
    brew_prefix=$(brew --prefix openjdk@17 2>/dev/null || true)
    if [ -n "$brew_prefix" ] && [ -x "$brew_prefix/libexec/openjdk.jdk/Contents/Home/bin/java" ]; then
      export JAVA_HOME="$brew_prefix/libexec/openjdk.jdk/Contents/Home"
    fi
  fi
  if [ -z "${JAVA_HOME:-}" ] && [ -x /usr/libexec/java_home ]; then
    jh=$(/usr/libexec/java_home -v 17 2>/dev/null || true)
    if [ -n "$jh" ] && [ -x "$jh/bin/java" ]; then
      export JAVA_HOME="$jh"
    fi
  fi
fi

log_both "================================================================"
log_both "Parallel Codex Runner 全量本地验证 ($STAMP)"
log_both "Repo: $SCRIPT_DIR"
log_both "================================================================"
{
  printf 'Date:        %s\n' "$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
  printf 'Host:        %s (%s)\n' "$(uname -s)" "$(uname -m)"
  if command -v sw_vers >/dev/null 2>&1; then
    printf 'macOS:       %s %s\n' "$(sw_vers -productVersion)" "$(sw_vers -buildVersion)"
  fi
  if command -v git >/dev/null 2>&1; then
    printf 'Git:         %s @ %s\n' "$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)" "$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
  fi
  printf 'Root Python: %s (%s)\n' "${ROOT_PY:-MISSING}" "$("${ROOT_PY:-true}" --version 2>&1 || true)"
  printf 'Relay Py:    %s (%s)\n' "${RELAY_PY:-MISSING}" "$("${RELAY_PY:-true}" --version 2>&1 || true)"
  printf 'codex CLI:   %s\n' "$(command -v codex >/dev/null 2>&1 && codex --version 2>&1 | head -n 1 || echo MISSING)"
  printf 'swift:       %s\n' "$(command -v swift >/dev/null 2>&1 && swift --version 2>&1 | head -n 1 || echo MISSING)"
  printf 'rg:          %s\n' "$(command -v rg >/dev/null 2>&1 && rg --version 2>&1 | head -n 1 || echo MISSING)"
  printf 'node:        %s\n' "$(command -v node >/dev/null 2>&1 && node -v 2>&1 || echo MISSING)"
  printf 'JAVA_HOME:   %s\n' "${JAVA_HOME:-MISSING}"
  if [ -n "${JAVA_HOME:-}" ] && [ -x "$JAVA_HOME/bin/java" ]; then
    printf 'java:        %s\n' "$("$JAVA_HOME/bin/java" -version 2>&1 | head -n 1)"
  fi
  printf '\n'
} | tee -a "$SUMMARY_FILE" "$ALL_LOG"

OVERALL_FAILED=0
RESULTS_LINES=""
FAILED_LOGS=()

run_in_directory() (
  cd -- "$1" || exit 1
  shift
  "$@"
)

run_stage() {
  stage_id="$1"
  stage_title="$2"
  stage_log="$LATEST_DIR/${stage_id}.log"
  shift 2

  printf '\n' | tee -a "$ALL_LOG"
  printf '>>> [%s] %s\n' "$stage_id" "$stage_title" | tee -a "$ALL_LOG"
  start_ts=$(date +%s)

  # Run command capturing stdout+stderr while streaming live to Terminal and logs.
  (
    "$@"
  ) 2>&1 | tee "$stage_log" | tee -a "$ALL_LOG"
  rc=${PIPESTATUS[0]}

  end_ts=$(date +%s)
  elapsed=$((end_ts - start_ts))

  if [ "$rc" -eq 0 ]; then
    status="PASS"
  else
    status="FAIL (exit=$rc)"
    OVERALL_FAILED=1
    FAILED_LOGS+=("$stage_log")
  fi

  line=$(printf '%-20s | %-15s | %4ss | %s' "$stage_id" "$status" "$elapsed" "$stage_title")
  RESULTS_LINES="${RESULTS_LINES}${line}
"
  printf '<<< [%s] %s (%ss)\n' "$stage_id" "$status" "$elapsed" | tee -a "$ALL_LOG"
}

skip_stage() {
  stage_id="$1"
  stage_title="$2"
  reason="$3"
  stage_log="$LATEST_DIR/${stage_id}.log"
  printf 'SKIPPED: %s\n' "$reason" | tee "$stage_log" | tee -a "$ALL_LOG"
  line=$(printf '%-20s | %-15s | %4ss | %s (%s)' "$stage_id" "SKIP" "0" "$stage_title" "$reason")
  RESULTS_LINES="${RESULTS_LINES}${line}
"
  OVERALL_FAILED=1
}

# Stage 1: Conversation protocol generated-files check
if [ -n "$ROOT_PY" ] && [ -f "$SCRIPT_DIR/scripts/generate_conversation_protocol.py" ]; then
  run_stage "01-protocol" "Protocol Schema Sync Check" \
    env PYTHONPATH="$SCRIPT_DIR/src:$SCRIPT_DIR" "$ROOT_PY" "$SCRIPT_DIR/scripts/generate_conversation_protocol.py" --check
else
  skip_stage "01-protocol" "Protocol Schema Sync Check" "python or script missing"
fi

# Stage 2: Full Python test suite (pytest)
if [ -n "$ROOT_PY" ]; then
  # pytest also collects function tests and installs the isolated test home.
  # Never label a partial unittest discovery run as the full Python suite.
  run_stage "02-python" "Python Full Test Suite (install '.[dev]' first)" \
    env PYTHONPATH="$SCRIPT_DIR/src:$SCRIPT_DIR" "$ROOT_PY" -m pytest "$SCRIPT_DIR/tests" -v --tb=short
else
  skip_stage "02-python" "Python Full Test Suite" "python3 missing"
fi

# Stage 3: pcr-relay server tests
if [ -n "$RELAY_PY" ] && [ -d "$SCRIPT_DIR/remote/server/tests" ]; then
  relay_dir="$SCRIPT_DIR/remote/server"
  if "$RELAY_PY" -m pytest --version >/dev/null 2>&1; then
    run_stage "03-relay" "pcr-relay Server Tests (pytest)" \
      run_in_directory "$relay_dir" env PYTHONPATH="$relay_dir" "$RELAY_PY" -m pytest tests -v --tb=short
  else
    run_stage "03-relay" "pcr-relay Server Tests (unittest)" \
      run_in_directory "$relay_dir" env PYTHONPATH="$relay_dir" "$RELAY_PY" -m unittest discover -s tests -p 'test_*.py' -v
  fi
else
  skip_stage "03-relay" "pcr-relay Server Tests" "relay python missing"
fi

# Stage 4: macOS client tests (static guards, ProtocolContract, RelayBootstrap, SwiftPM suites, AppIcon)
if [ "$(uname -s)" = "Darwin" ] && command -v swift >/dev/null 2>&1; then
  run_stage "04-macos" "macOS Client Tests (test-client.sh)" \
    sh "$SCRIPT_DIR/apps/macos/scripts/test-client.sh"
  if [ -n "$ROOT_PY" ]; then
    run_stage "04-navigation" "macOS navigation, reconnection and offline delivery" \
      "$ROOT_PY" "$SCRIPT_DIR/scripts/test-macos-navigation.py" --skip-build
  else
    skip_stage "04-navigation" "macOS navigation, reconnection and offline delivery" "python3 missing"
  fi
else
  skip_stage "04-macos" "macOS Client Tests" "requires macOS + Swift/Xcode"
fi

# Stage 5: Android Gradle unit tests + androidTest compilation check
if [ -x "$SCRIPT_DIR/apps/android/gradlew" ] && [ -n "${JAVA_HOME:-}" ] && [ -x "$JAVA_HOME/bin/java" ]; then
  run_stage "05-android" "Android Unit Tests + AndroidTest Compile" \
    run_in_directory "$SCRIPT_DIR/apps/android" ./gradlew :app:testDebugUnitTest :app:compileDebugAndroidTestKotlin --console=plain
else
  skip_stage "05-android" "Android Unit Tests + AndroidTest Compile" "JDK 17 or gradlew missing"
fi

# Final summary
{
  printf '\n================================================================\n'
  printf '汇总结果 / Summary\n'
  printf '================================================================\n'
  printf '%s' "$RESULTS_LINES"
  printf '================================================================\n'
  if [ "$OVERALL_FAILED" -eq 0 ]; then
    printf 'OVERALL: ALL STAGES PASSED\n'
  else
    printf 'OVERALL: SOME STAGES FAILED OR SKIPPED (see per-stage logs)\n'
  fi
} | tee -a "$SUMMARY_FILE" "$ALL_LOG"

# Bash 3.2 treats an empty array as unset under nounset.
if [ "${#FAILED_LOGS[@]}" -gt 0 ]; then
  for stage_log in "${FAILED_LOGS[@]}"; do
    {
      printf '\n--- TAIL OF %s (last 80 lines) ---\n' "$(basename "$stage_log")"
      tail -n 80 "$stage_log"
    } >> "$SUMMARY_FILE"
  done
fi

date -u +"%Y-%m-%dT%H:%M:%SZ" > "$LATEST_DIR/DONE"

printf '\n================================================================\n'
printf '验证结束。汇总结果和各阶段日志保存在 %s\n' "$LATEST_DIR"
printf 'Verification complete. See %s for results and failure details.\n' "$SUMMARY_FILE"
printf '================================================================\n\n'

if [ -t 0 ]; then
  read -r -n 1 -p "按任意键关闭此终端窗口..." _ || true
  printf '\n'
fi

exit "$OVERALL_FAILED"
