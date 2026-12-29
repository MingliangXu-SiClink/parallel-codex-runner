#!/bin/zsh
# Deploy source changes to the active pcrd runtime venv and restart.
# Usage: ./scripts/deploy-pcrd-dev.sh [--no-restart] [--allow-idle-workers] [--in-place] [--force]
#   --no-restart         stage/sync code only; do not switch LaunchAgent or restart pcrd
#   --allow-idle-workers proceed when only idle persistent_workers remain (still blocks active_runs)
#   --in-place           sync directly into the active runtime dir instead of cloning a new immutable dir
#   --force              skip the live-Agent and leftover-database safety checks

set -euo pipefail

ROOT=${0:A:h:h}
LABEL="com.parallelcodexrunner.pcrd"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
FORCE=0
ALLOW_IDLE_WORKERS=0
RESTART=1
IN_PLACE=0
KEEP_DEV_RUNTIMES=2

for arg in "$@"; do
    case "$arg" in
        --force) FORCE=1 ;;
        --allow-idle-workers) ALLOW_IDLE_WORKERS=1 ;;
        --no-restart) RESTART=0 ;;
        --in-place) IN_PLACE=1 ;;
        -h|--help)
            print "Usage: $0 [--no-restart] [--allow-idle-workers] [--in-place] [--force]"
            exit 0
            ;;
        *)
            print -u2 "Unknown argument: $arg"
            print -u2 "Usage: $0 [--no-restart] [--allow-idle-workers] [--in-place] [--force]"
            exit 2
            ;;
    esac
done

die() {
    print -r -u2 -- "deploy-pcrd-dev: $*"
    exit 1
}

# Runtime Python and live state dir come from the LaunchAgent plist.
RUNTIME_PYTHON=$(/usr/libexec/PlistBuddy -c "Print :ProgramArguments:0" "$PLIST" 2>/dev/null || true)
if [[ -z "$RUNTIME_PYTHON" ]]; then
    die "Cannot read runtime Python from $PLIST"
fi

STATE_DIR=""
integer i=1
while arg=$(/usr/libexec/PlistBuddy -c "Print :ProgramArguments:$i" "$PLIST" 2>/dev/null); do
    if [[ "$arg" == "--state-dir" ]]; then
        STATE_DIR=$(/usr/libexec/PlistBuddy -c "Print :ProgramArguments:$((i + 1))" "$PLIST" 2>/dev/null || true)
        break
    elif [[ "$arg" == --state-dir=* ]]; then
        STATE_DIR=${arg#--state-dir=}
        break
    fi
    (( i += 1 ))
done
if [[ -z "$STATE_DIR" ]]; then
    STATE_DIR="$HOME/Library/Application Support/parallel-codex-runner/remote"
fi
DB="$STATE_DIR/pcr_state.sqlite3"

RUNTIME_SITE=$("$RUNTIME_PYTHON" -I -c "import site; print(site.getsitepackages()[0])")
CURRENT_DEST="$RUNTIME_SITE/parallel_codex_runner_core"
if [[ ! -d "$CURRENT_DEST" ]]; then
    die "Package not found at $CURRENT_DEST"
fi
SRC="$ROOT/src/parallel_codex_runner_core"

RUNTIME_BIN_DIR="${RUNTIME_PYTHON:h}"
RUNTIME_DIR="${RUNTIME_BIN_DIR:h}"
RUNTIME_PARENT="${RUNTIME_DIR:h}"
RUNTIME_PYTHON_NAME="${RUNTIME_PYTHON:t}"
RUNTIME_DIR_NAME="${RUNTIME_DIR:t}"

IMMUTABLE=0
if (( ! IN_PLACE )); then
    if [[ "${RUNTIME_BIN_DIR:t}" == "bin" && "${RUNTIME_PARENT:t}" == "runtime" && -d "$RUNTIME_DIR" ]]; then
        IMMUTABLE=1
    else
        print "Note: runtime path is not under .../runtime/<ver>/bin; falling back to --in-place sync."
    fi
fi

pcrd_cli_with() {
    local py="$1"
    shift
    "$py" -I -m parallel_codex_runner_core.remote.daemon --state-dir "$STATE_DIR" "$@"
}

pcrd_cli() {
    pcrd_cli_with "$RUNTIME_PYTHON" "$@"
}

pcrd_pid() {
    launchctl print "$DOMAIN/$LABEL" 2>/dev/null \
        | awk '/^[[:space:]]*pid = [0-9]+/ { print $3; exit }'
}

update_plist_python() {
    local plist_path="$1"
    local target_python="$2"
    "$target_python" -I -c '
import os, plistlib, sys
plist_path, target_python = sys.argv[1], sys.argv[2]
with open(plist_path, "rb") as fh:
    payload = plistlib.load(fh)
args = list(payload.get("ProgramArguments") or [])
if not args:
    raise SystemExit("ProgramArguments is empty in plist")
args[0] = target_python
payload["ProgramArguments"] = args
tmp = f"{plist_path}.deploy.{os.getpid()}.tmp"
with open(tmp, "wb") as fh:
    plistlib.dump(payload, fh, sort_keys=False)
    fh.flush()
    os.fsync(fh.fileno())
os.chmod(tmp, 0o600)
os.replace(tmp, plist_path)
' "$plist_path" "$target_python"
}

bootstrap_launch_agent() {
    launchctl bootout "$DOMAIN" "$PLIST" 2>/dev/null || launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    for boot_try in {1..10}; do
        if launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null; then
            return 0
        fi
        sleep 0.5
    done
    return 1
}

print "Runtime Python: $RUNTIME_PYTHON"
print "State dir:      $STATE_DIR"
if (( IMMUTABLE )); then
    print "Deploy mode:    immutable versioned runtime clone"
else
    print "Deploy mode:    in-place sync"
fi

# --- Pre-flight 1: never restart under live background Agents. -------------
OLD_PID=$(pcrd_pid || true)
if [[ -n "$OLD_PID" && $FORCE -eq 0 ]]; then
    if ! HEALTH_JSON=$(pcrd_cli status 2>&1); then
        die "pcrd (pid $OLD_PID) is running but its health query failed, so live Agents cannot be ruled out:
$HEALTH_JSON
Re-run with --force to deploy anyway."
    fi
    if ! BUSY=$(print -r -- "$HEALTH_JSON" | "$RUNTIME_PYTHON" -I -c '
import json, sys
allow_idle = sys.argv[1] == "1"
health = json.load(sys.stdin)
pcr = health.get("pcr") or {}
delivery = health.get("prompt_delivery") or {}
problems = []
if pcr.get("active_runs"):
    problems.append("pcr.active_runs: " + ", ".join(map(str, pcr["active_runs"])))
if pcr.get("persistent_workers"):
    if allow_idle:
        print("Note: proceeding past idle pcr.persistent_workers: " + ", ".join(map(str, pcr["persistent_workers"])), file=sys.stderr)
    else:
        problems.append("pcr.persistent_workers: " + ", ".join(map(str, pcr["persistent_workers"])))
if delivery.get("pending_count") or delivery.get("active_count"):
    problems.append("prompt_delivery: pending=%s active=%s" % (delivery.get("pending_count", 0), delivery.get("active_count", 0)))
if health.get("prompt_admission_count"):
    problems.append("prompt_admission_count: %s" % health["prompt_admission_count"])
print("\n".join(problems))
' "$ALLOW_IDLE_WORKERS"); then
        die "Cannot parse pcrd health response:
$HEALTH_JSON
Re-run with --force to deploy anyway."
    fi
    if [[ -n "$BUSY" ]]; then
        die "pcrd (pid $OLD_PID) has live background work; deploying now could interrupt it:
$BUSY
Wait for these to finish (or stop them), or re-run with --force."
    fi
fi

# --- Pre-flight 2: legacy JSON written after the SQLite DB (leftover DB). ---
if [[ -f "$DB" && $FORCE -eq 0 ]]; then
    DB_REF="$DB"
    # In WAL mode the main file only changes on checkpoint; use the newer one.
    if [[ -f "$DB-wal" && "$DB-wal" -nt "$DB" ]]; then
        DB_REF="$DB-wal"
    fi
    NEWER=()
    for legacy in "$STATE_DIR/plugin/runs.json" "$STATE_DIR/follow-up-queues.json" "$STATE_DIR/workspaces.json"; do
        if [[ -f "$legacy" && "$legacy" -nt "$DB_REF" ]]; then
            NEWER+=("$legacy")
        fi
    done
    if (( ${#NEWER} > 0 )); then
        die "Legacy JSON state is newer than the SQLite state DB:
  DB: $DB_REF ($(stat -f '%Sm' "$DB_REF"))
$(for f in "${NEWER[@]}"; do print "  newer: $f ($(stat -f '%Sm' "$f"))"; done)
An older (JSON-only) build likely ran after this DB was created, so the DB may be a
stale leftover that would shadow those writes. Inspect/move $DB aside, or re-run
with --force if the JSON changes are already reflected in SQLite."
    fi
fi

# --- Import pre-flight of the source tree with the runtime's dependencies. --
"$RUNTIME_PYTHON" -I -c '
import sys
sys.path.insert(0, sys.argv[1])
import parallel_codex_runner_core.remote.daemon, parallel_codex_runner_core.plugin.worker
' "$ROOT/src" || die "Source tree failed to import with $RUNTIME_PYTHON; nothing was deployed."

# --- Timestamped backup of live state and LaunchAgent plist. ---------------
STAMP=$(date +%Y%m%d-%H%M%S)
BACKUP_DIR="$STATE_DIR/backups/pre-deploy-$STAMP"
mkdir -p "$BACKUP_DIR"
chmod 700 "$STATE_DIR/backups" "$BACKUP_DIR" 2>/dev/null || true
if [[ -f "$PLIST" ]]; then
    cp -p "$PLIST" "$BACKUP_DIR/$LABEL.plist"
fi
if [[ -f "$STATE_DIR/plugin/runs.json" ]]; then
    mkdir -p "$BACKUP_DIR/plugin"
    cp -a "$STATE_DIR/plugin/runs.json" "$BACKUP_DIR/plugin/"
fi
for item in "$STATE_DIR/follow-up-queues.json" "$STATE_DIR/workspaces.json" \
            "$STATE_DIR/commands" "$STATE_DIR/conversation-state"; do
    if [[ -e "$item" ]]; then
        cp -a "$item" "$BACKUP_DIR/"
    fi
done
if [[ -f "$DB" ]]; then
    "$RUNTIME_PYTHON" -I -c '
import os, sqlite3, sys
src_path, dst_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(src_path, timeout=10.0)
dst = sqlite3.connect(dst_path)
try:
    src.execute("PRAGMA busy_timeout = 10000")
    src.backup(dst)
finally:
    dst.close()
    src.close()
os.chmod(dst_path, 0o600)
' "$DB" "$BACKUP_DIR/pcr_state.sqlite3" || die "SQLite online backup failed; nothing was deployed."
fi
print "Backed up live state to $BACKUP_DIR"

TARGET_PYTHON="$RUNTIME_PYTHON"
TARGET_SITE="$RUNTIME_SITE"
TARGET_DEST="$CURRENT_DEST"
NEW_RUNTIME_DIR=""
BASE_RUNTIME_NAME="${RUNTIME_DIR_NAME%%-dev-[0-9]*}"

if (( IMMUTABLE )); then
    NEW_RUNTIME_DIR="$RUNTIME_PARENT/${BASE_RUNTIME_NAME}-dev-${STAMP}"
    if [[ -e "$NEW_RUNTIME_DIR" ]]; then
        NEW_RUNTIME_DIR="${NEW_RUNTIME_DIR}-$$"
    fi
    print "Cloning runtime $RUNTIME_DIR → $NEW_RUNTIME_DIR"
    if ! cp -ca "$RUNTIME_DIR" "$NEW_RUNTIME_DIR" 2>/dev/null; then
        rm -rf "$NEW_RUNTIME_DIR"
        cp -a "$RUNTIME_DIR" "$NEW_RUNTIME_DIR"
    fi

    TARGET_PYTHON="$NEW_RUNTIME_DIR/bin/$RUNTIME_PYTHON_NAME"
    if [[ ! -x "$TARGET_PYTHON" ]]; then
        rm -rf "$NEW_RUNTIME_DIR"
        die "Cloned runtime is missing executable $TARGET_PYTHON"
    fi

    TARGET_SITE=$("$TARGET_PYTHON" -I -c '
from pathlib import Path
import site, sys
expected = Path(sys.argv[1]).resolve()
site_dir = Path(site.getsitepackages()[0])
if not site_dir.resolve().is_relative_to(expected):
    raise SystemExit(f"site-packages {site_dir} is outside {expected}")
print(site_dir)
' "$NEW_RUNTIME_DIR") || {
        rm -rf "$NEW_RUNTIME_DIR"
        die "Cloned runtime resolved site-packages outside $NEW_RUNTIME_DIR; aborting to protect active runtime."
    }
    TARGET_DEST="$TARGET_SITE/parallel_codex_runner_core"
    if [[ ! -d "$TARGET_DEST" ]]; then
        rm -rf "$NEW_RUNTIME_DIR"
        die "Package not found in cloned runtime at $TARGET_DEST"
    fi
fi

print "Syncing $SRC → $TARGET_DEST"
rsync -a --delete \
    --exclude '__pycache__' \
    --exclude '*.pyc' \
    "$SRC/" "$TARGET_DEST/"
if [[ -f "$ROOT/src/parallel_codex_runner.py" && -f "$TARGET_SITE/parallel_codex_runner.py" ]]; then
    cp -p "$ROOT/src/parallel_codex_runner.py" "$TARGET_SITE/parallel_codex_runner.py"
fi

# Clear stale bytecode
find "$TARGET_DEST" -name '*.pyc' -delete
find "$TARGET_DEST" -name '__pycache__' -type d -empty -delete

# --- Import pre-flight of the installed package, BEFORE any restart. -------
if ! "$TARGET_PYTHON" -I -c '
from pathlib import Path
import sys
import parallel_codex_runner_core as pkg
import parallel_codex_runner_core.remote.daemon
import parallel_codex_runner_core.plugin.worker
expected = Path(sys.argv[1]).resolve()
actual = Path(pkg.__file__).resolve()
if not actual.is_relative_to(expected):
    raise SystemExit(f"Imported package from {actual}, expected under {expected}")
' "$TARGET_DEST"; then
    if (( IMMUTABLE )) && [[ -n "$NEW_RUNTIME_DIR" ]]; then
        rm -rf "$NEW_RUNTIME_DIR"
    fi
    die "Installed package failed to import; pcrd was NOT restarted. Restore from $BACKUP_DIR or fix and redeploy."
fi

if (( ! RESTART )); then
    if (( IMMUTABLE )); then
        print "Staged immutable runtime at $NEW_RUNTIME_DIR (--no-restart: LaunchAgent unchanged)."
    else
        print "Synced in-place (--no-restart: pcrd not restarted)."
    fi
    exit 0
fi

rollback_immutable() {
    print -u2 "deploy-pcrd-dev: rolling back LaunchAgent to $RUNTIME_PYTHON..."
    if [[ -f "$BACKUP_DIR/$LABEL.plist" ]]; then
        cp -p "$BACKUP_DIR/$LABEL.plist" "$PLIST.rollback.$$.tmp"
        chmod 600 "$PLIST.rollback.$$.tmp"
        mv -f "$PLIST.rollback.$$.tmp" "$PLIST"
    fi
    bootstrap_launch_agent || print -u2 "deploy-pcrd-dev: warning: rollback bootstrap returned non-zero"
    if [[ -n "$NEW_RUNTIME_DIR" && -d "$NEW_RUNTIME_DIR" ]]; then
        rm -rf "$NEW_RUNTIME_DIR"
    fi
}

if (( IMMUTABLE )); then
    print "Switching LaunchAgent to $TARGET_PYTHON and restarting pcrd..."
    if ! update_plist_python "$PLIST" "$TARGET_PYTHON"; then
        rm -rf "$NEW_RUNTIME_DIR"
        die "Failed to update $PLIST; active runtime was not modified."
    fi
    if ! bootstrap_launch_agent; then
        rollback_immutable
        die "Failed to bootstrap updated LaunchAgent; rolled back to $RUNTIME_PYTHON."
    fi
else
    print "Restarting pcrd..."
    launchctl kickstart -k "$DOMAIN/$LABEL"
fi

# --- Post-restart health check (up to 30s). --------------------------------
HEALTHY=0
NEW_PID=""
for attempt in {1..30}; do
    sleep 1
    NEW_PID=$(pcrd_pid || true)
    if [[ -z "$NEW_PID" || "$NEW_PID" == "$OLD_PID" ]]; then
        continue
    fi
    if STATUS=$(pcrd_cli_with "$TARGET_PYTHON" status 2>/dev/null) \
        && print -r -- "$STATUS" | "$TARGET_PYTHON" -I -c 'import json,sys; sys.exit(0 if json.load(sys.stdin).get("status") == "ok" else 1)'; then
        HEALTHY=1
        break
    fi
done
if (( ! HEALTHY )); then
    if (( IMMUTABLE )); then
        rollback_immutable
        die "New pcrd runtime did not become healthy within 30s (pid: ${NEW_PID:-none}); rolled back to $RUNTIME_PYTHON. Check: $RUNTIME_PYTHON -m parallel_codex_runner_core.remote.daemon --state-dir \"$STATE_DIR\" service-logs"
    fi
    die "pcrd did not become healthy within 30s (pid: ${NEW_PID:-none}). Check: $TARGET_PYTHON -m parallel_codex_runner_core.remote.daemon --state-dir \"$STATE_DIR\" service-logs"
fi

VERSION=$(pcrd_cli_with "$TARGET_PYTHON" call system.capabilities 2>/dev/null \
    | "$TARGET_PYTHON" -I -c 'import json,sys; print(json.load(sys.stdin).get("daemon_version") or "unknown")' 2>/dev/null \
    || print unknown)
ACTIVE_DB=$(lsof -nP -p "$NEW_PID" -Fn 2>/dev/null | sed -n 's/^n\(.*\.sqlite3\)$/\1/p' | sort -u | head -1 || true)
if [[ -z "$ACTIVE_DB" ]]; then
    ACTIVE_DB="$DB (expected; not yet opened by pid $NEW_PID)"
fi
print "pcrd healthy: pid $NEW_PID, daemon_version $VERSION"
print "Active Python:   $TARGET_PYTHON"
print "Active SQLite DB: $ACTIVE_DB"

# --- Safe GC of older unreferenced immutable -dev-* runtime directories. ---
is_runtime_in_use() {
    local dir="$1"
    "$TARGET_PYTHON" -I -c '
import os, subprocess, sys
needle = sys.argv[1]
skip = {os.getpid(), os.getppid()}
res = subprocess.run(
    ["ps", "-ax", "-o", "pid=,args="],
    capture_output=True,
    text=True,
    check=False,
)
for line in res.stdout.splitlines():
    parts = line.strip().split(None, 1)
    if len(parts) < 2:
        continue
    try:
        pid = int(parts[0])
    except ValueError:
        continue
    if pid in skip:
        continue
    if needle in parts[1]:
        sys.exit(0)
sys.exit(1)
' "$dir"
}

if (( IMMUTABLE )); then
    kept=0
    for candidate in "$RUNTIME_PARENT/${BASE_RUNTIME_NAME}-dev-"*(/NOn); do
        if [[ "$candidate" == "$NEW_RUNTIME_DIR" || "$candidate" == "$RUNTIME_DIR" ]]; then
            continue
        fi
        (( kept += 1 ))
        if (( kept <= KEEP_DEV_RUNTIMES )); then
            continue
        fi
        if is_runtime_in_use "$candidate"; then
            print "Keeping old runtime still referenced by a process: $candidate"
            continue
        fi
        print "Pruning old dev runtime: $candidate"
        rm -rf "$candidate"
    done
fi

print "Done."
