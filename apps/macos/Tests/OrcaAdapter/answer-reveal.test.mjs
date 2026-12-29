import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { resolve } from 'node:path'

// Load the adapter together with the pinned Orca implementation. The build
// fixture includes both esbuild and an integrity-checked offline source slice.
const root = resolve(process.argv[2])
const { build } = createRequire(resolve(root, 'package.json'))('esbuild')
const result = await build({
  entryPoints: [resolve(root, 'answer-reveal.ts')],
  alias: { '@upstream-shared': resolve(root, 'vendor/orca/src/shared') },
  bundle: true, write: false, format: 'esm', platform: 'node'
})
const js = Buffer.from(result.outputFiles[0].contents).toString('base64')
const {
  startNativeChatTextReveal: start,
  nativeChatTextAppended: animates,
  receiveNativeChatText: receive
} = await import('data:text/javascript;base64,' + js)

const text = 'Existing reply'
const first = start(text, true, undefined, true, 0)
assert.equal(first.shown, text.length)
const paragraph = text + '\n\nBackground work completed'
assert.equal(animates(first, paragraph), false)
const caughtUp = receive(first, paragraph, true, false, 1)
assert.equal(caughtUp.shown, paragraph.length)
assert.deepEqual(caughtUp.arrivals, [])

const stream = paragraph + ' while you were reading'
assert.equal(animates(caughtUp, stream), true)
const partial = receive(caughtUp, stream, true, false, 2)
assert.ok(partial.shown >= paragraph.length && partial.shown < stream.length)
assert.equal(receive(partial, stream, true, true, 3).shown, stream.length)
assert.equal(receive(partial, stream, false, false, 3).shown, stream.length)
assert.equal(receive(partial, stream, true, false, 1000).shown, stream.length)
console.log('Reply motion preserves history, live updates, settlement and reduced motion.')
