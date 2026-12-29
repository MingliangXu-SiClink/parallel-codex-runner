"""Exercise the renderer's real npm, tracing and cache paths in a disposable copy."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


MAC = Path(__file__).resolve().parents[1]
HOST = MAC / "OrcaConversation"


def digest(root: Path) -> dict[str, str]:
    return {file.relative_to(root).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in root.rglob("*") if file.is_file()}


def verify(directory: Path) -> None:
    scripts = directory / "scripts"
    host = directory / HOST.name
    scripts.mkdir()
    host.mkdir()
    for name in ("build-conversation.sh", "sync-orca-vendor.sh", "orca-build.zsh"):
        shutil.copy2(MAC / "scripts" / name, scripts)
    for file in HOST.iterdir():
        if file.is_file() and not file.name.startswith("."):
            shutil.copy2(file, host / file.name)

    env = {key: value for key, value in os.environ.items() if not key.startswith("ORCA_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    checkout = HOST / ".upstream" / "orca"
    if checkout.is_dir():
        (host / ".upstream").mkdir()
        (host / ".upstream" / "orca").symlink_to(checkout, target_is_directory=True)

    def build(*, failure: str | None = None, **options: str) -> None:
        result = subprocess.run([scripts / "build-conversation.sh"], cwd=directory, env={**env, **options},
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=300)
        if failure is None and result.returncode != 0:
            raise RuntimeError(result.stdout[-2000:])
        if failure is not None and (result.returncode == 0 or failure not in result.stdout):
            raise RuntimeError(f"Expected {failure!r}, got {result.stdout[-1000:]}")

    build()
    output = host / "output"
    original = digest(output)
    subprocess.run([scripts / "sync-orca-vendor.sh"], cwd=directory,
                   env={**env, "ORCA_VENDOR_SKIP_NPM": "1"}, timeout=300, check=True)
    if digest(output) != original:
        raise RuntimeError("Collecting the offline slice changed the published renderer")
    # No checkout is available at the default path for the remaining builds.
    (host / ".upstream").rename(host / "source-cache")
    build()
    offline = digest(output)
    for tree in (original, offline):
        tree.pop("inputs.sha256")
    if original != offline:
        raise RuntimeError("Online and offline builds differ")
    subprocess.run(["node", MAC / "Tests/OrcaAdapter/answer-reveal.test.mjs", host],
                   env=env, timeout=30, check=True)
    expected = digest(output)
    marker = output / "inputs.sha256"
    cache_key = marker.read_bytes()
    published = marker.stat().st_mtime_ns
    build()
    if marker.stat().st_mtime_ns != published:
        raise RuntimeError("Unchanged inputs should reuse the published renderer")

    asset = host / "vendor/orca/resources/minimax-icon.svg"
    contents = asset.read_bytes()
    asset.write_bytes(contents + b" ")
    build(failure="does not match manifest.json")
    if digest(output) != expected:
        raise RuntimeError("A rejected offline input replaced the published renderer")
    asset.write_bytes(contents)

    (output / "index.html").write_text("incomplete", encoding="utf-8")
    build()
    if digest(output) != expected:
        raise RuntimeError("The cache reused damaged output")
    build(ORCA_SOURCE=str(host / "source-cache/orca"))
    if marker.read_bytes() == cache_key:
        raise RuntimeError("Explicit builds require a separate cache key")
    build()
    if digest(output) != expected:
        raise RuntimeError("A custom source took precedence over the default build")
    print(f"Renderer checks passed for {len(offline)} files, including recovery after input and output damage.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="pcr renderer ") as temp:
        verify(Path(temp).resolve())
