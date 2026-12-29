# Parallel Codex for macOS

This SwiftUI/AppKit package builds the **Parallel Codex** conversation app for
Mac. Recent conversations are the primary navigation; Workspaces behave like
chat projects, while computer selection and connection details stay behind a
compact picker or Settings. The app connects through the Relay to one or more
macOS or Linux computers running the independent Parallel Codex machine service.
Agent conversations render Markdown headings, lists, links, tables, quotes, and
code blocks; command activity remains selectable plain text.
Workspace file links remain on the end-to-end encrypted controller channel. Small
Markdown files open in a native selectable reader, while other files download to
the app's private cache and open with the user's chosen macOS application.

Phone pairing is intentionally a one-step user flow: open **Connect Your Phone** and
scan the generated QR code. Server addresses, enrollment credentials, and internal
device identifiers are installation details and never appear in the app.

The standard macOS **Settings** window contains the selected computer's default
conversation profile. Newly added workspaces on that computer copy its Agent,
model, synthesis, and workspace-behavior defaults while existing workspaces keep
their own settings.

In a workspace, choose **Choose Codex Conversations**. Browse or search the
Codex conversations on the selected computer, preview their messages, and
select the conversations to bring into the workspace. Open an imported
conversation to read its messages in order and continue in the regular composer.
PCR replies appear below the imported messages in the same searchable transcript.
Selecting the same Codex conversation again reuses the existing import in this workspace.

**Settings > App > Codex Accounts** manages accounts on the selected computer.
Use **ChatGPT Login** to add an account, then select **Switch** to choose it.
PCR stores these accounts independently of the system Codex configuration.
API-key login and custom service configuration are no longer supported.
Existing Agent credential homes are retained.

Launching the app opens one main window. **File > New Window** opens an additional
conversation window when needed; **File > Restore Other Windows** restores saved
additional windows explicitly. A Dock reopen reuses an existing window or opens
the main window. Closing or reopening client windows does not stop Agents.

**Settings > App > Software Update** checks the private release catalog through
the already connected computer. A newer build is downloaded by `pcrd` with a
short-lived one-use ticket. The app checks the archive's size and SHA-256,
bundle/version and strict deep signature against the current publisher. After
the user chooses **Restart to Update**, the helper replaces only the verified
application bundle and relaunches in the background. Failure restores the
previous program, never an older copy of drafts, messages or receipts. No public
download URL or Relay credential is exposed to the desktop application.

Source-verified unsigned/local validation packages are not releases in this
authenticated catalog. A release is available to **Software Update** only after
its signed archive and exact metadata have been published to the Relay. Do not
weaken signature verification to update an unsigned validation installation;
an explicitly authorized, publisher-verified program replacement is needed to
return that installation to the signed channel.

## Closing the Client

Closing a window, quitting, and restarting to update are not result-adoption
actions. Even if the visible Agent has completed, those actions only persist
drafts, navigation, cached answers and reading position. They do not adopt a
result, synchronize its files, stop other Agents or remove candidate workspaces.
Reopening retains all candidates and their original adoption states, so the user
can continue comparing and select another Agent. Browsing or selecting a result
does not confirm adoption. Explicit result/continuation commands retain their
own business semantics; already authorized background work is not paused by
closing its viewer.

## Development

Use Xcode with Swift 6, Git, Node 22, npm and ripgrep. Install the
[Python project](../../CONTRIBUTING.md) in a virtual environment first. For
regular use, the client expects a separate local `pcrd`. On a fresh machine,
run `pcrd serve` in another terminal. If the service is already running, use
it as is. The checks below can run against disposable data without a live
Codex account.

From the repository root, build and test the host, then exercise navigation,
reconnection and message delivery against a private service. A local Codex
fixture supplies the answers, so the timings exclude model and network latency.

```bash
apps/macos/scripts/test-client.sh
python scripts/test-macos-navigation.py --skip-build
```

For interactive development, prepare WebKit resources before starting SwiftPM.
Run the first script again after changing an adapter or its pinned dependency.

```bash
cd apps/macos
./scripts/build-conversation.sh
swift run ParallelCodex
```

To build a local bundle in `apps/macos/dist` without setting up signing,
run these commands from `apps/macos`. The resource check exercises packaged
math, syntax highlighting, translations and third-party notices without opening
a window.

```bash
PCR_MAC_DISABLE_LOCAL_SIGNING=1 ./scripts/build-app.sh
"dist/Parallel Codex.app/Contents/MacOS/Parallel Codex" --pcr-resource-smoke-test
```

The builder assembles the app in a temporary folder beside the output. It
publishes a complete bundle in one filesystem operation. If an input is missing,
signing fails or the volume cannot swap directories, the last build stays in
place. Use `PCR_APP_OUTPUT_DIR` to choose a different build directory.

For signed builds, configure the identity described below and run
`./scripts/build-app.sh`. The upgrade check in `./scripts/test-installed-upgrade.sh`
builds two versions and verifies their signatures and resources in a temporary
Applications directory. Set `PCR_INTERACTIVE_QA_AUTHORIZED=1` only for a separate
foreground window test.

### Orca conversation interface

The app builder compiles the WebKit resources from the pinned Orca checkout
when the generated bundle is missing or the adapter changes. The initial build
uses Node.js, npm, and the upstream Git repository. PCR uses Orca's conversation
surface, transcript controller, tool disclosure, Find bar, composer field and
option pickers, queue cards and editor, and question card at the pinned
MIT-licensed revision. The Swift host supplies transcripts and owns workspace
files, drafts, queue admission, and Agent lifecycle.

```bash
ORCA_SOURCE=/absolute/path/to/pinned/orca ./scripts/build-conversation.sh
```

For offline development, `./scripts/sync-orca-vendor.sh` collects the pinned
renderer inputs from a clean checkout and compares both builds byte for byte.
The original offline copy stays in place until verification succeeds. The
optional slice covers Orca source files. SwiftPM and npm still need their
dependencies cached. Custom `ORCA_SOURCE` builds cannot populate the default
cache. Run `python3 scripts/test-conversation-build.py` to exercise this
workflow in a temporary copy, including damaged input and output files.

The project tree uses Orca's workspace card template. Expanding a project
lists its conversations while preserving the current Agent and draft. The
project menu offers creation and import. Conversation titles support inline
renaming, and their context menu offers pinning and deletion. The title bar
keeps the open file or diff available when the user returns to the conversation.

The numbered Agent switcher stays below the title. Hover for a local preview
or use Command-Shift-[ and Command-Shift-] to browse in tab order. Dragging an
answer changes its position and preserves the number assigned to its role.
The answer list filters names, local excerpts, statuses and recommendation
labels. Return opens a sole match. Escape clears the filter.

Choose Compare on another row to put it beside the current answer. Each
column keeps its reading position when you swap sides. Expand the shared
question to review a long prompt. The original draft and follow-up target
stay in place while you browse. Read alone changes the visible answer.
Use this answer applies the chosen column through the existing result operation.

Simultaneous Agent requests have individual selectors, and secret answers use
password fields. Reloading a failed surface preserves the session and its queue.

### Local signing

For release builds, the packaging script removes local object paths from
the staged executable before signing. Keep the original SwiftPM build and
the matching dSYM for crash analysis. Debug builds retain their debug map.

The default store is `~/Library/Application Support/Parallel Codex/Signing/Release`
(directory mode 700). `private-key.pem` is AES-256-CBC encrypted PKCS8 with 100,000
PBKDF2 iterations; it and the tool-generated `signing-password` are owner-only.
The private key is decrypted into a pipe for signing, never into a routine build
artifact. `certificate.pem` and `requirements.csreq` contain public identity data.
The old signing keychain is preserved separately, not reset or consulted.

Signing uses the upstream `rcodesign` 0.29.0 tool at `Release/tools/rcodesign`,
verified against its official release checksum. The arm64 release archive SHA-256
is `d1a532150adaf90048260d76359261aa716abafc45c53c5dc18845029184334a`.
Keep its upstream `COPYING` file with the tool. `PCR_MAC_RCODESIGN` and
`PCR_MAC_SIGNING_DIR` allow an explicitly configured build environment; no tool is
downloaded or trusted implicitly by the build. Signing is entirely offline,
ignores ambient signer configuration, preserves hardened-runtime flags, and is
followed by the unchanged native `codesign --verify --deep --strict` check.

The generated credential is build-tool state, not a password the user should
know. A wrong/missing credential, unsafe permissions or mismatched key/certificate
stops the build before compilation; it never opens a dialog or silently changes
publisher. Creating a missing identity requires the explicit
`PCR_MAC_ALLOW_SIGNING_IDENTITY_CREATION=1` opt-in. Replacing a publisher requires
human authorization and a one-time client-only migration, not an updater
verification exception. The release identity is internally self-signed, not an
Apple Developer ID or notarized distribution, and adds no system trust setting.

Signing-store regression: `python3 scripts/test-signing-store.py`. The separate
`python3 scripts/test-build-without-signing.py` gate proves that explicitly
disabled signing touches neither the signing store nor signing/Keychain tools.

Install `pcrd` separately on every computer that will run Codex. The desktop app
does not embed, start, stop, or own that service, so closing or uninstalling the
app never stops an active run. On macOS, install it as a login LaunchAgent; on
Linux, the same command installs a systemd user service:

```bash
export PCR_RELAY_MAC_ENROLLMENT_TOKEN="..."
pcrd install-service --server-url https://pcr.example.com
```

The installer writes these values to owner-only machine-service state; they are not
embedded in the Mac app. An already installed service can be updated with `pcrd
configure-server`; no app restart is required. The app talks only to the local Unix
socket. `pcrd` owns the controller keys and tokens, keeps the encrypted Relay
connection alive, and forwards requests to whichever trusted macOS or Linux machine
the user selects.
