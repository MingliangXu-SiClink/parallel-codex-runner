"""Exercise the archive checker without reading Git history or real keys."""
from io import BytesIO
from pathlib import Path
import runpy
import tarfile

import pytest


checker = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "check-source-archive.py"))


def bundle(tmp_path, extra, missing=None):
    archive = tmp_path / "fixture.tar.gz"
    files = {path: b"data" for path in checker["REQUIRED"] if path != missing}
    files.update(extra)
    with tarfile.open(archive, "w:gz") as tar:
        for path, content in files.items():
            member = tarfile.TarInfo(checker["PREFIX"] + "/" + path)
            member.size = len(content)
            tar.addfile(member, BytesIO(content))
    return checker["check"](archive)[1]


def test_accepts_templates_and_checks_the_shipped_inputs(tmp_path):
    assert bundle(tmp_path, {"remote/server/.env.example": b"example"}) == []
    assert bundle(tmp_path, {}, missing="LICENSE") == ["Missing source file LICENSE"]


def test_local_links_and_bilingual_screenshot_sources_must_ship(tmp_path):
    page = b"""[Directory](../assets/) [Details](../README.md#details) [Image](../assets/one%20two.png)
<picture><source srcset="../assets/dark.png"><img src="../assets/light.png"></picture>
[An example](https://example.test) [On this page](#example)
~~~
[This example is literal text](missing.txt)
~~~
"""
    files = {"docs/guide.md": page, "assets/one two.png": b"1", "assets/light.png": b"2"}
    assert bundle(tmp_path, files) == ["Missing local link target in docs/guide.md at line 2"]
    files["assets/dark.png"] = b"3"
    assert bundle(tmp_path, files) == []


@pytest.mark.parametrize("path", [
    "../foreign", ".git/config", "remote/qa/note.md", "apps/macos/.build/cache",
    "apps/macos/OrcaConversation/output/app.js", "auth.json", "remote/server/.env",
    "state.sqlite3", "apps/android/keystore.properties", "remote/infra/site/deploy.md",
    "remote/WORK_PROCESS_REQUIREMENTS.md",
    "archives/state.sqlite3-wal", "state.db-shm", "temporary.SQLITE-journal", "Signing.P12", "AuthKey.p8",
])
def test_rejects_local_files(tmp_path, path):
    assert any(path in issue for issue in bundle(tmp_path, {path: b"sample"}))


def test_reports_only_filename_even_at_a_read_boundary(tmp_path):
    value = b"x" * (128 * 1024 - 10) + b"sk-proj-" + b"sample" * 6
    assert bundle(tmp_path, {"notes.txt": value}) == ["Possible credential in notes.txt"]


def test_distinguishes_key_data_from_a_header_assertion(tmp_path):
    marker = b"-----BEGIN " + b"ENCRYPTED PRIVATE KEY-----"
    assert bundle(tmp_path, {"test.py": b'assert header == "' + marker + b'"'}) == []
    for newline in (b"\n", b"\r\n", b"\\n"):
        assert bundle(tmp_path, {"local.pem": marker + newline + b"A" * 64}) == [
            "Possible credential in local.pem"
        ]
