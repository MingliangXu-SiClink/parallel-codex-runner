#!/bin/bash
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
"$ROOT/scripts/build-conversation.sh"
DEVELOPER_DIR=$(xcode-select -p)
# AppKit suites share NSApplication and its main run loop. Focus-changing
# interaction suites are opt-in so ordinary checks never interrupt desktop work.
BUILD_ARGS=(--package-path "$ROOT")
TEST_ARGS=(--disable-xctest --enable-swift-testing --no-parallel --filter 'TranscriptLayoutTests|ClientTransportTests|EditorInteractionTests|ReviewWorkspaceTests|SidebarLayoutTests')
if [[ "${PCR_INTERACTIVE_QA_AUTHORIZED:-0}" != "1" ]]; then
  TEST_ARGS+=(--skip 'EditorInteractionTests|InteractionContractTests|NativeMotionTests')
  while IFS= read -r interactive_file; do
    case "$interactive_file" in
      */EditorInteractionTests.swift|*/InteractionContractTests.swift|*/NativeMotionTests.swift) ;;
      *) printf '%s\n' "Unclassified foreground test: $interactive_file" >&2; exit 1 ;;
    esac
  done < <(rg -l '\.activate\(|\.orderFront|\.makeKeyAndOrderFront|CGEventPost|\.post\(tap:|NSWorkspace\.shared\.open|\.setActivationPolicy' "$ROOT/Tests" || true)
fi
if [[ -n "${PCR_MAC_BUILD_JOBS:-}" ]]; then
  BUILD_ARGS+=(--jobs "$PCR_MAC_BUILD_JOBS")
fi
if [[ -n "${PCR_MAC_SDK:-}" ]]; then
  BUILD_ARGS+=(--sdk "$PCR_MAC_SDK" --build-system native)
fi

# Command Line Tools ships Swift Testing outside the default framework search
# path. Full Xcode supplies these paths through SwiftPM automatically.
if [[ "$DEVELOPER_DIR" == */CommandLineTools ]]; then
  FRAMEWORKS="$DEVELOPER_DIR/Library/Developer/Frameworks"
  BUILD_ARGS+=(
    -Xswiftc -F -Xswiftc "$FRAMEWORKS"
    -Xlinker -rpath -Xlinker "$FRAMEWORKS"
    -Xlinker -rpath -Xlinker "$DEVELOPER_DIR/Library/Developer/usr/lib"
  )
fi

# Resolve dependencies with the normal SwiftPM cache. AppKit tests must use
# a disposable Application Support directory, defaults domain and IPC paths.
swift build "${BUILD_ARGS[@]}" --build-tests
test_home=$(mktemp -d "${TMPDIR:-/tmp}/pcr-mac-tests.XXXXXXXX")
trap 'rm -rf -- "$test_home"' EXIT
unset PCR_STATE_DB_PATH PCR_STATE_DB_DIR PCR_CODEX_AUTH_SOURCE CODEX_HOME
export HOME="$test_home" CFFIXED_USER_HOME="$test_home"
swift test "${BUILD_ARGS[@]}" --skip-build --disable-automatic-resolution "${TEST_ARGS[@]}"
