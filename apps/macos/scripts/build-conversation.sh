#!/bin/zsh
# Prepare the same WebKit assets for swift run, SwiftPM tests and app bundles.
set -euo pipefail

PROJECT=${0:A:h:h}
cd "$PROJECT/OrcaConversation"
source "$PROJECT/scripts/orca-build.zsh"
pcr_orca_lock "$PROJECT"

revision=$(tr -d '[:space:]' < upstream-revision)
if [[ ! "$revision" =~ '^[0-9a-f]{40}$' ]]; then
    print -u2 -- "Expected a full Git revision in OrcaConversation/upstream-revision."
    exit 1
fi

# Hash contents, including every input in the optional offline slice.
# A checkout can leave stale generated files with newer modification times.
source_hash() {
    {
        shasum -a 256 -- *(N.) ../scripts/build-conversation.sh ../scripts/orca-build.zsh
        if [[ -f vendor/orca/manifest.json ]]; then assets_hash vendor/orca; fi
    } | shasum -a 256
}
assets_hash() {
    (cd "$1" && shasum -a 256 -- **/*(.N) | shasum -a 256)
}
inputs=$(source_hash)
# Custom input or trace builds must not be reused as the default renderer.
if [[ -n ${ORCA_SOURCE:-} || -n ${ORCA_TRACE_OUT:-} ]]; then
    inputs="external:$inputs"
fi
if [[ -n ${ORCA_TRACE_OUT:-} ]]; then export ORCA_TRACE_OUT="${ORCA_TRACE_OUT:A}"; fi
stamp="$PROJECT/.build/orca-assets.sha256"
if [[ -z ${ORCA_SOURCE:-} && -z ${ORCA_TRACE_OUT:-} && -f output/inputs.sha256 &&
      -f "$stamp" && "$(<output/inputs.sha256)" == "$inputs" &&
      "$(assets_hash output)" == "$(<"$stamp")" ]]; then
    exit 0
fi

work=$(mktemp -d "$PROJECT/.build/orca.XXXXXXXX")
cleanup() {
    if [[ -d "$work/previous" && ! -e output ]]; then
        mv "$work/previous" output || return 1
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT

# A developer-provided checkout takes precedence over the optional offline
# slice. A new checkout is published only after the pinned commit is present.
source_root=${ORCA_SOURCE:-}
if [[ -z "$source_root" && -f vendor/orca/manifest.json ]]; then
    source_root="$PWD/vendor/orca"
fi
if [[ -z "$source_root" ]]; then
    source_root="$PWD/.upstream/orca"
    if [[ ! -d "$source_root" ]]; then
        mkdir -p .upstream
        if [[ -f .upstream/orca.tar.gz ]]; then
            mkdir "$work/checkout"
            tar -xzf .upstream/orca.tar.gz -C "$work/checkout"
        else
            git clone --filter=blob:none --depth 1 --no-checkout \
                https://github.com/stablyai/orca.git "$work/checkout"
            git -C "$work/checkout" sparse-checkout set src/renderer/src src/shared src/runtime src/preload resources
            git -C "$work/checkout" fetch --depth 1 origin "$revision"
            git -C "$work/checkout" checkout --detach "$revision"
        fi
        [[ $(git -C "$work/checkout" rev-parse HEAD) == "$revision" ]] || {
            print -u2 -- "The cached Orca source does not match upstream-revision."
            exit 1
        }
        mv "$work/checkout" "$source_root"
    fi
    pcr_orca_check_checkout "$source_root" "$revision"
fi

lock_hash=$({ cat package.json package-lock.json; uname -sm; } | shasum -a 256)
lock_stamp=node_modules/.pcr-package-lock.sha256
if [[ ! -f "$lock_stamp" || "$(<"$lock_stamp")" != "$lock_hash" ||
      ! -x node_modules/.bin/tailwindcss || ! -x node_modules/.bin/esbuild ]]; then
    npm ci --ignore-scripts --no-audit --no-fund
    print -r -- "$lock_hash" > "$lock_stamp"
fi

# Keep the last good renderer available if esbuild, Tailwind or asset copying
# fails. The adapter reads its inputs relative to the working directory.
mkdir "$work/host"
cp -- *(N.) "$work/host/"
ln -s "$PWD/node_modules" "$work/host/node_modules"
source_root=${source_root:A}
pcr_orca_build "$work/host" "$source_root"
bundle="$work/host/output"
for asset in index.html app.js app.css theme.css math.css workbench.html workbench.js workbench.css \
    media.html media.js LICENSE-Orca ThirdPartyNotices.txt upstream-revision; do
    [[ -s "$bundle/$asset" ]] || { print -u2 -- "Missing renderer asset: $asset"; exit 1; }
done
grep -q "pcrPatchMessages" "$bundle/app.js" || { print -u2 -- "Missing PCR host bridge."; exit 1; }
if [[ $(source_hash) != "${inputs#external:}" ]] || ! cmp -s upstream-revision "$bundle/upstream-revision"; then
    print -u2 -- "Renderer sources changed during the build. Run the command again."
    exit 1
fi
print -r -- "$inputs" > "$bundle/inputs.sha256"
assets_hash "$bundle" > "$work/digest"
if [[ -e output ]]; then mv output "$work/previous"; fi
mv "$bundle" output
mv "$work/digest" "$stamp"
