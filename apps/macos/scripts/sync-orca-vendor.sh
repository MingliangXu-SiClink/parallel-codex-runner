#!/bin/zsh
#
# sync-orca-vendor.sh - vendor the exact Orca slice that OrcaConversation needs.
#
# Usage:
#   apps/macos/scripts/sync-orca-vendor.sh [ORCA_CHECKOUT]
#
# Run this after changing apps/macos/OrcaConversation/upstream-revision, then
# commit apps/macos/OrcaConversation/vendor/orca together with that revision.
# From then on, build-app.sh and `node build.mjs` (with ORCA_SOURCE unset) build
# offline from the vendored files, verifying each one against manifest.json.
#
# How the slice is chosen:
#   1. Build once against a full checkout at upstream-revision with
#      ORCA_TRACE_OUT set. build.mjs records every esbuild metafile input, every
#      file it reads directly (CSS, locales, fonts, mascot assets, sidebar style
#      anchors), and every path Tailwind scans through `@source`.
#   2. Copy those files, the upstream LICENSE, every stylesheet under
#      src/renderer/src/assets (for nested @import rules), and the
#      package.json / tsconfig*.json files esbuild consults along the way.
#   3. Write manifest.json with the revision and the SHA-256 of each file.
#   4. Rebuild from the vendored slice alone and require byte-identical output.
#      Any failure restores the previous vendor/orca.
#
# Arguments and environment:
#   ORCA_CHECKOUT           Full Orca checkout to slice. Defaults to $ORCA_SOURCE,
#                           then OrcaConversation/.upstream/orca, which is cloned
#                           at upstream-revision when missing.
#   ORCA_VENDOR_VERIFY=0    Keep the slice even if its output differs from the
#                           reference build (the rebuild itself still must pass).
#   ORCA_VENDOR_SKIP_NPM=1  Reuse the existing node_modules instead of `npm ci`.

set -euo pipefail

SCRIPT_DIR=${0:A:h}
source "$SCRIPT_DIR/orca-build.zsh"
PROJECT_DIR=$(dirname -- "$SCRIPT_DIR")
ORCA_PROJECT="$PROJECT_DIR/OrcaConversation"
VENDOR_DIR="$ORCA_PROJECT/vendor/orca"
DEFAULT_CHECKOUT="$ORCA_PROJECT/.upstream/orca"
ORCA_REMOTE="https://github.com/stablyai/orca.git"

fail() {
    printf 'sync-orca-vendor: %s\n' "$*" >&2
    exit 1
}

command -v git >/dev/null 2>&1 || fail "git is required."
command -v node >/dev/null 2>&1 || fail "node is required."
command -v npm >/dev/null 2>&1 || fail "npm is required."

pcr_orca_lock "$PROJECT_DIR"
REVISION=$(tr -d '[:space:]' < "$ORCA_PROJECT/upstream-revision")
[[ "$REVISION" =~ '^[0-9a-f]{40}$' ]] || fail "upstream-revision must be a full commit hash."
CHECKOUT=${1:-${ORCA_SOURCE:-"$DEFAULT_CHECKOUT"}}

if [[ ! -d "$CHECKOUT" && "$CHECKOUT" == "$DEFAULT_CHECKOUT" ]]; then
    echo "Cloning Orca at ${REVISION:0:12} into $CHECKOUT"
    mkdir -p "$(dirname -- "$CHECKOUT")"
    git clone --filter=blob:none --depth 1 --no-checkout "$ORCA_REMOTE" "$CHECKOUT"
    git -C "$CHECKOUT" sparse-checkout set src/renderer/src src/shared src/runtime src/preload resources
    git -C "$CHECKOUT" fetch --depth 1 origin "$REVISION"
    git -C "$CHECKOUT" checkout --detach "$REVISION"
fi
[[ -d "$CHECKOUT" ]] || fail "Orca checkout not found: $CHECKOUT"
pcr_orca_check_checkout "$CHECKOUT" "$REVISION"
CHECKOUT=${CHECKOUT:A}

WORK=$(mktemp -d "$PROJECT_DIR/.build/orca-vendor.XXXXXXXX")
cleanup() {
    if [[ -d "$WORK/previous" && ! -e "$VENDOR_DIR" ]]; then
        mv "$WORK/previous" "$VENDOR_DIR" || return 1
    fi
    rm -rf -- "$WORK"
}
trap cleanup EXIT

# Run both builds away from the live output and node_modules. Publish the
# verified slice only after every check has passed.
mkdir "$WORK/host"
cd "$ORCA_PROJECT"
cp -- *(N.) "$WORK/host/"
cd "$WORK/host"
if [[ ${ORCA_VENDOR_SKIP_NPM:-0} == 1 ]]; then
    ln -s "$ORCA_PROJECT/node_modules" node_modules
else
    npm ci --ignore-scripts --no-audit --no-fund
fi

echo "Tracing the Orca inputs of a reference build from $CHECKOUT"
ORCA_TRACE_OUT="$WORK/trace.json" pcr_orca_build "$PWD" "$CHECKOUT"
mv output "$WORK/reference-output"

cat > "$WORK/slice.mjs" <<'NODE'
// Copies the traced Orca files into a staging directory and writes manifest.json.
import { createHash } from 'node:crypto'
import fs from 'node:fs/promises'
import { existsSync } from 'node:fs'
import { dirname, join, relative, resolve, sep } from 'node:path'

const [tracePath, checkoutPath, stagingPath, revision, listPath] = process.argv.slice(2)
const checkout = resolve(checkoutPath)
const staging = resolve(stagingPath)
const trace = JSON.parse(await fs.readFile(tracePath, 'utf8'))
if (resolve(trace.source) !== checkout) throw new Error('The trace was recorded for a different checkout.')
if (trace.revision !== revision) throw new Error('The trace was recorded for a different revision.')

const skipped = new Set(['.git', 'node_modules', '.DS_Store'])
const selected = new Set()
const inside = path => {
  const absolute = resolve(path)
  return absolute.startsWith(checkout + sep) ? absolute : undefined
}

async function add(path, accept = () => true) {
  const absolute = inside(path)
  if (!absolute) return
  let stat
  try { stat = await fs.stat(absolute) } catch { return }
  if (stat.isDirectory()) {
    for (const entry of await fs.readdir(absolute)) {
      if (!skipped.has(entry)) await add(join(absolute, entry), accept)
    }
  } else if (stat.isFile() && accept(absolute)) {
    selected.add(relative(checkout, absolute))
  }
}

for (const path of [...trace.inputs, ...trace.reads, ...trace.scanned]) await add(path)
// Tailwind follows nested @import rules that build.mjs does not read itself.
await add(join(checkout, 'src/renderer/src/assets'), path => path.endsWith('.css'))
for (const entry of await fs.readdir(checkout)) {
  if (/^licen[sc]e(?:\.|$)/i.test(entry)) await add(join(checkout, entry))
}

// esbuild consults package.json and tsconfig.json beside and above each source
// file, and follows relative tsconfig `extends` chains.
const configs = ['package.json', 'tsconfig.json']
const pending = [...selected]
while (pending.length > 0) {
  const file = pending.pop()
  for (let directory = dirname(join(checkout, file)); ; directory = dirname(directory)) {
    for (const name of configs) {
      const config = join(directory, name)
      const key = relative(checkout, config)
      if (!selected.has(key) && existsSync(config)) {
        selected.add(key)
        pending.push(key)
      }
    }
    if (directory === checkout || !directory.startsWith(checkout + sep)) break
  }
  if (!/(?:^|[\\/])tsconfig[^\\/]*\.json$/.test(file)) continue
  const text = await fs.readFile(join(checkout, file), 'utf8')
  const value = /"extends"\s*:\s*(\[[^\]]*\]|"[^"]*")/.exec(text)?.[1] ?? ''
  for (const [, target] of value.matchAll(/"([^"]+)"/g)) {
    if (!target.startsWith('.')) continue
    const base = resolve(dirname(join(checkout, file)), target)
    const config = inside(existsSync(base) ? base : base + '.json')
    if (!config || !existsSync(config)) continue
    const key = relative(checkout, config)
    if (!selected.has(key)) {
      selected.add(key)
      pending.push(key)
    }
  }
}

await fs.rm(staging, { recursive: true, force: true })
const files = {}
let bytes = 0
for (const file of [...selected].sort()) {
  const data = await fs.readFile(join(checkout, file))
  const target = join(staging, file)
  await fs.mkdir(dirname(target), { recursive: true })
  await fs.writeFile(target, data)
  files[file.split(sep).join('/')] = createHash('sha256').update(data).digest('hex')
  bytes += data.length
}
const manifest = {
  schemaVersion: 1,
  upstream: 'https://github.com/stablyai/orca',
  revision,
  generatedBy: 'apps/macos/scripts/sync-orca-vendor.sh',
  files
}
await fs.writeFile(join(staging, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n')
await fs.writeFile(listPath, Object.keys(files).join('\n') + '\n')
console.log(`Vendored ${Object.keys(files).length} Orca files (${(bytes / 1048576).toFixed(1)} MiB) at ${revision.slice(0, 12)}.`)
NODE

cat > "$WORK/compare.mjs" <<'NODE'
// Exits non-zero unless both build outputs contain identical files and bytes.
import { createHash } from 'node:crypto'
import fs from 'node:fs/promises'
import { join, relative } from 'node:path'

async function digests(root, directory = root, result = new Map()) {
  for (const entry of await fs.readdir(directory, { withFileTypes: true })) {
    const path = join(directory, entry.name)
    if (entry.isDirectory()) await digests(root, path, result)
    else result.set(relative(root, path), createHash('sha256').update(await fs.readFile(path)).digest('hex'))
  }
  return result
}

const [reference, candidate] = await Promise.all(process.argv.slice(2).map(root => digests(root)))
const differences = [...new Set([...reference.keys(), ...candidate.keys()])].sort()
  .filter(name => reference.get(name) !== candidate.get(name))
if (differences.length > 0) {
  console.error('The vendored build differs from the reference build:')
  for (const name of differences) console.error('  ' + name)
  process.exit(1)
}
console.log(`Vendored build output matches the reference build (${reference.size} files).`)
NODE

node "$WORK/slice.mjs" "$WORK/trace.json" "$CHECKOUT" "$WORK/vendor" "$REVISION" "$WORK/files.txt"

echo "Rebuilding from the offline slice"
unset ORCA_TRACE_OUT
pcr_orca_build "$PWD" "$WORK/vendor"
if [[ ${ORCA_VENDOR_VERIFY:-1} != 0 ]]; then
    node "$WORK/compare.mjs" "$WORK/reference-output" output
fi

if git -C "$ORCA_PROJECT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    sed 's|^|vendor/orca/|' "$WORK/files.txt" > "$WORK/to-check"
    if git -C "$ORCA_PROJECT" check-ignore --no-index --stdin < "$WORK/to-check"; then
        fail "Git ignores the vendored files above. Update .gitignore and try again."
    elif [[ $? != 1 ]]; then
        fail "Unable to check the Git ignore rules."
    fi
fi

mkdir -p "$(dirname -- "$VENDOR_DIR")"
if [[ -e "$VENDOR_DIR" ]]; then mv "$VENDOR_DIR" "$WORK/previous"; fi
mv "$WORK/vendor" "$VENDOR_DIR"
echo "vendor/orca now pins Orca ${REVISION:0:12}. Commit it with upstream-revision."
