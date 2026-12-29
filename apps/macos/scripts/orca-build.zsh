# Shared by build-conversation.sh and sync-orca-vendor.sh. Callers own the
# temporary host and the lock, so a failed build cannot alter a running WebView.
pcr_orca_lock() {
    zmodload zsh/system
    local lock="$1/.build/orca-build.lock"
    mkdir -p "$1/.build"
    touch "$lock"
    typeset -g pcr_orca_lock_fd
    zsystem flock -t 300 -f pcr_orca_lock_fd "$lock"
}

pcr_orca_check_checkout() {
    local checkout="$1" expected="$2" actual changes
    actual=$(git -C "$checkout" rev-parse HEAD)
    if [[ "$actual" != "$expected" ]]; then
        print -u2 -- "Orca is at $actual. Expected $expected from upstream-revision."
        return 1
    fi
    changes=$(git -C "$checkout" status --porcelain --untracked-files=normal)
    if [[ -n "$changes" ]]; then
        print -u2 -- "Orca has local changes. Use a clean checkout to reproduce the pinned build."
        return 1
    fi
}

pcr_orca_build() (
    local host="$1" upstream="$2"
    cd "$host"
    # Keep paths stable in esbuild's chunk hashes across cache and vendor roots.
    ln -s "$upstream" upstream
    trap 'unlink upstream' EXIT
    ORCA_SOURCE="$PWD/upstream" node build.mjs
)
