# Security and private reports

If an issue could expose credentials, conversations or files, contact the maintainers privately. Use the repository's private vulnerability reporting option when available. Otherwise ask for a private contact without disclosing the issue publicly.

Include the affected client, build, operating system, the expected behavior and a minimal reproduction using disposable accounts and invented text. Remove personal paths, tokens, QR codes and device identifiers. Send only the data needed to reproduce the problem.

## What a user should know

- Each working copy separates file changes. **Agent commands** can still use the permissions, tools and network access available to their process. Choose a workspace and accounts appropriate for the task.
- **One-shot CLI requests** can write the recommended result back to the source folder. Use `--no-sync-back` to leave that copy step out. Review the files before adopting changes.
- An Agent may send **task context** to its configured provider. Synthesis and review may send excerpts from multiple answers and changed files. Treat prompts, artifacts and histories as private.
- A **paired controller** can browse directories accessible to the account running `pcrd`. Review [remote permissions and release checks](remote/SECURITY.md) before connecting devices or deploying a relay.

## Before sharing source or logs

Keep local signing material, account storage, environment files, service data, run directories and device backups outside release archives. Use a separate test home, a private socket and synthetic conversations for reproductions.

The repository uses `export-ignore` for site-specific deployment notes, internal handoffs and workstation QA records. A clean source export omits Git history. Making an existing repository public would also expose its prior commits and refs. Review those separately before changing visibility.

From a reviewed commit, create and check a local export with the following commands.

```sh
mkdir -p dist
git archive --format=tar.gz --prefix=parallel-codex-runner/ -o dist/source.tar.gz HEAD
python scripts/check-source-archive.py dist/source.tar.gz
```

The check looks for common private files, credentials and missing build inputs. Inspect the content manually as well. It cannot establish that every secret has been found.
