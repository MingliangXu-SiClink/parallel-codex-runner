"""Check the actual git archive before sharing it. Never unpack members or log their contents."""
from __future__ import annotations

import argparse
from pathlib import Path, PurePosixPath
import posixpath
import re
import tarfile
from urllib.parse import unquote, urlsplit


PREFIX = "parallel-codex-runner"
REQUIRED = {
    "ARCHITECTURE.md", "src/parallel_codex_runner_core/native_history.py",
    "LICENSE", "README.md", "README.zh-CN.md", "CONTRIBUTING.md", "SECURITY.md",
    "pyproject.toml", "uv.lock",
    "apps/macos/scripts/build-conversation.sh",
    "apps/macos/scripts/orca-build.zsh", "apps/macos/scripts/test-conversation-build.py",
    "apps/macos/scripts/sync-orca-vendor.sh", "scripts/test-macos-navigation.py",
    "scripts/benchmark-read-paths.py", "src/parallel_codex_runner_core/plugin/answer_pages.py",
    "src/parallel_codex_runner_core/plugin/history_pages.py", "src/parallel_codex_runner_core/plugin/operation_pages.py",
    "apps/macos/OrcaConversation/LICENSE-Orca", "apps/macos/OrcaConversation/OFL-Geist.txt",
    "apps/macos/scripts/publish-build.swift",
    "apps/macos/OrcaConversation/package-lock.json", "apps/macos/OrcaConversation/upstream-revision",
    "apps/android/gradle/wrapper/gradle-wrapper.jar", "tests/conftest.py",
    "tests/fixtures/codex_delivery.py", "apps/macos/Tests/ClientTransport/IsolatedDeliveryTests.swift",
}
INTERNAL = {
    "AGENTS.md", "MAIN_AGENT_HANDOFF.md", "PCR_HANDOFF.md", "PENDING_FIXES.md",
    "OPERATIONAL_UX_BUGS_FOUND.md", "remote/WORK_PROCESS_REQUIREMENTS.md",
}
LOCAL = {
    ".git", ".venv", ".build", "__pycache__", ".DS_Store", ".pytest_cache",
    ".codex", ".codex_parallel_runs", ".gradle", ".upstream", "node_modules",
    "auth.json", "signing-password", "keystore.properties", "local.properties",
}
PRIVATE_SUFFIXES = (".jks", ".key", ".keystore", ".p8", ".p12", ".pfx", ".db", ".sqlite", ".sqlite3", ".pyc")
DATABASE_AUXILIARY = re.compile(r"\.(?:db|sqlite3?)-(?:wal|shm|journal)$", re.IGNORECASE)
SECRET = re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----(?:\r?\n|\\n)[A-Za-z0-9+/]{16,}"
                    rb"|(?:ghp_|github_pat_|sk-proj-|sk-live-)[A-Za-z0-9_-]{20,}")
DOCUMENT_LINK = re.compile(r'\]\(([^)\s]+)|(?:src|srcset|href)="([^"]+)"')


def local_links(document: PurePosixPath, text: str):
    """Find project-relative Markdown links and HTML picture sources outside code fences."""
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        mark = line.lstrip()[:3]
        if mark in ("~~~", "```"):
            if fence is None:
                fence = mark
            elif fence == mark:
                fence = None
            continue
        if fence:
            continue
        for match in DOCUMENT_LINK.finditer(line):
            url = urlsplit(match[1] or match[2])
            if url.scheme or url.netloc or not url.path:
                continue
            target = posixpath.normpath(document.parent / unquote(url.path))
            yield document, number, target


def private_path(path: PurePosixPath) -> bool:
    name = path.name
    return (
        str(path) in INTERNAL
        or path.is_relative_to("remote/qa")
        or path.is_relative_to("remote/infra")
        or path.is_relative_to("apps/macos/OrcaConversation/output")
        or not LOCAL.isdisjoint(path.parts)
        or name.lower().endswith(PRIVATE_SUFFIXES)
        or DATABASE_AUXILIARY.search(name) is not None
        or ((name.startswith(".env") or name.endswith(".env")) and not name.endswith(".example"))
    )


def check(archive: Path) -> tuple[int, list[str]]:
    files = set()
    issues = []
    links = []
    directories = {"."}
    with tarfile.open(archive, "r|*") as bundle:
        for member in bundle:
            path = PurePosixPath(member.name)
            if ".." in path.parts or not path.is_relative_to(PREFIX) or not (member.isfile() or member.isdir()):
                issues.append(f"Unexpected archive entry {member.name!r}")
                continue
            relative = path.relative_to(PREFIX)
            if private_path(relative):
                issues.append(f"Local or internal path {relative}")
            if member.isdir():
                continue
            files.add(str(relative))
            directories.update(map(str, relative.parents))
            handle = bundle.extractfile(member)
            assert handle is not None
            markdown = relative.suffix == ".md" and {"Vendor", "_vendor"}.isdisjoint(relative.parts)
            content = bytearray()
            tail = b""
            while block := handle.read(128 * 1024):
                chunk = tail + block
                if SECRET.search(chunk):
                    issues.append(f"Possible credential in {relative}")
                    break
                tail = chunk[-80:]
                if markdown:
                    content.extend(block)
            if markdown:
                try:
                    links.extend(local_links(relative, content.decode("utf-8")))
                except ValueError:
                    issues.append(f"Unreadable documentation or malformed link in {relative}")
    for document, number, target in links:
        if target not in files and target not in directories:
            issues.append(f"Missing local link target in {document} at line {number}")
    issues.extend(f"Missing source file {name}" for name in sorted(REQUIRED - files))
    return len(files), issues


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="git archive with --prefix=parallel-codex-runner/")
    total, problems = check(parser.parse_args().archive)
    if problems:
        raise SystemExit("\n".join(problems))
    print(f"Checked {total} source files in the archive.")
