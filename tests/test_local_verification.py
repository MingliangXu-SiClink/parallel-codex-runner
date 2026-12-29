"""Run the Finder entry point in a synthetic checkout without launching apps."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(os.name != "posix" or not shutil.which("bash"), reason="Finder script requires Bash")
@pytest.mark.parametrize("failed", [False, True])
def test_local_checks_respect_paths_isolation_and_individual_results(tmp_path, failed):
    root = tmp_path / 'PCR "checkout" $sample'
    root.mkdir()
    script = shutil.copy2(Path(__file__).resolve().parents[1] / "run-all-tests.command", root)
    (root / "remote/server/tests").mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "scripts/generate_conversation_protocol.py").touch()
    tools = root / "tools"

    def executable(name, source):
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text("#!/bin/sh\nset -eu\n" + source)
        path.chmod(0o755)

    executable("tools/uname", "echo Darwin")
    for name in ("codex", "swift", "rg", "node"):
        executable(f"tools/{name}", 'echo "fixture"')
    executable(".venv/bin/python", """
case "$*" in
    *--version*) echo "fixture";;
    *pytest*--tb=short*)
        if [ "$PWD" = "$CHECKOUT/remote/server" ]; then
            echo "Relay checked"
        elif [ "$FAIL_PYTHON" = 1 ]; then
            echo "Core failed"
            exit 42
        fi;;
esac
""")
    executable("apps/macos/scripts/test-client.sh", """
test -z "${PCR_ISOLATED_PROVIDER_PROBE:-}${PCR_READONLY_NAVIGATION_PROBE:-}${PCR_INTERACTIVE_QA_AUTHORIZED:-}"
""")
    executable("apps/android/gradlew", """
test "$PWD" = "$CHECKOUT/apps/android"
echo "Android checked"
""")
    env = {
        "HOME": str(tmp_path), "JAVA_HOME": str(root), "CHECKOUT": str(root),
        "PATH": f"{tools}:/usr/bin:/bin:/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin",
        "FAIL_PYTHON": str(int(failed)), "PCR_ISOLATED_PROVIDER_PROBE": "unrelated",
        "PCR_READONLY_NAVIGATION_PROBE": "unrelated", "PCR_INTERACTIVE_QA_AUTHORIZED": "1",
    }
    executable("bin/java", 'echo "fixture"')
    result = subprocess.run(["bash", script], env=env, cwd=tmp_path, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30)
    logs = root / ".build/pcr-verify-logs/latest"
    summary = (logs / "summary.txt").read_text()
    assert "Relay checked" in result.stdout
    assert "Android checked" in result.stdout
    assert result.returncode == int(failed), summary
    assert (logs / "DONE").is_file()
    tails = [line for line in summary.splitlines() if line.startswith("--- TAIL OF")]
    assert len(tails) == int(failed), summary
    if failed:
        assert "02-python.log" in tails[0] and "Core failed" in summary
    else:
        assert "ALL STAGES PASSED" in summary
