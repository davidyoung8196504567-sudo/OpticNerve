"""The codelab (docs/codelab/opticnerve-oculix-qnx.md): its metadata as qnx/codelabs' landing page reads it, a
Duration for every step, and its copy in a qnx/codelabs checkout (host/tools/codelab_sync.py) the same as the master
here, so the two never drift apart. The copy is checked when the checkout is there (ON_CODELAB_DIR, default
~/src/codelabs), and skipped otherwise.
"""
import re
import subprocess
import sys

import pytest

from conftest import ROOT

NAME = "opticnerve-oculix-qnx"
MASTER = ROOT / "docs" / "codelab" / f"{NAME}.md"


def metadata():
    head = MASTER.read_text(encoding="utf-8").split("\n# ", 1)[0]
    return dict(m.groups() for m in re.finditer(r"^(\w+): (.*)$", head, re.M))


def test_codelab_metadata():
    """qnx/codelabs' readme: id is the file's name; categories, one level in tags, published (YYYY-MM-DD), status."""
    meta = metadata()
    assert meta.get("id") == NAME, meta
    for key in ("title", "summary", "categories", "tags", "published", "status", "authors"):
        assert meta.get(key), f"no {key}: {meta}"
    assert meta["tags"] in ("beginner", "intermediate", "advanced"), meta["tags"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\d", meta["published"]), meta["published"]
    assert meta["status"] in ("published", "draft", "hidden"), meta["status"]


def test_codelab_steps_have_a_duration():
    assert b"\r" not in MASTER.read_bytes(), "CR line ends: .gitattributes keeps docs/codelab/*.md LF"
    text = MASTER.read_text(encoding="utf-8")
    steps = re.findall(r"^## (.+)\n(.*)$", text, re.M)
    assert len(steps) > 5, steps
    assert all(re.fullmatch(r"Duration: \d+:\d\d", d) for _, d in steps), [s for s, d in steps if "Duration" not in d]


def test_codelab_copy_is_the_master():
    r = subprocess.run([sys.executable, str(ROOT / "host" / "tools" / "codelab_sync.py"), "--check"],
                       capture_output=True, text=True, timeout=60)
    if r.returncode == 2:
        pytest.skip(r.stdout.strip())
    assert r.returncode == 0, f"{r.stdout.strip()}: run python host/tools/codelab_sync.py, then commit and push there"


def test_codelab_images():
    """Every picture the master shows is a file beside it (shown by a bare name, as qnx/codelabs keeps them), a real PNG,
    JPEG or GIF of at most 1 MB, with alt text; and no image beside it goes unshown."""
    text = MASTER.read_text(encoding="utf-8")
    shown = re.findall(r"!\[([^\]]*)\]\(([^)\s]+)\)", text)
    assert shown, "the codelab shows no images"
    magic = {".png": b"\x89PNG", ".jpg": b"\xff\xd8\xff", ".gif": b"GIF8"}
    for alt, name in shown:
        assert re.fullmatch(r"[\w.-]+\.(png|jpg|gif)", name), f"{name}: not a bare image name beside the codelab"
        assert alt.strip(), f"{name}: no alt text"
        f = MASTER.parent / name
        assert f.is_file(), f"{name}: not in {MASTER.parent}"
        data = f.read_bytes()
        assert data.startswith(magic[f.suffix]) and len(data) <= 1 << 20, f"{name}: {len(data)} bytes"
    files = {p.name for p in MASTER.parent.iterdir() if p.suffix in (".png", ".jpg", ".gif")}
    assert files == {n for _, n in shown}, f"beside the codelab but not shown: {files - {n for _, n in shown}}"
