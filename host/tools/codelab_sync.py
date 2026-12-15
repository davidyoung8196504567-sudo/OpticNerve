#!/usr/bin/env python3
"""Keeps the codelab's copy in a qnx/codelabs checkout the same as its master in this repository.

    python host/tools/codelab_sync.py            copy docs/codelab/opticnerve-oculix-qnx.md, and the images it
                                                 shows, to the checkout's markdown/opticnerve-oculix-qnx/
    python host/tools/codelab_sync.py --check    say whether the copies are the same (exit 0) or not (exit 1); exit
                                                 2 when there is no checkout

The master is the one to edit: it lives beside the code it teaches, and readers of this repository have it even
before QNX publishes an update of their site. The checkout is ON_CODELAB_DIR (default ~/src/codelabs), a clone of
the fork of qnx/codelabs whose branch opticnerve-oculix-qnx is the codelab's pull request. A pull request there may
change only the codelab's own folder under markdown/, so that folder is all this writes. The images are the files
the master shows by a bare name (![...](launcher.png), the qnx/codelabs way: beside the .md), kept beside the master
in docs/codelab/; an image the master no longer shows is left in the checkout, for you to delete there. It commits and pushes
nothing: commit and push in the checkout, and render it there (claat export) when you want to see it.
tests/regression/test_codelab.py fails while the two differ.
"""
import hashlib, os, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "host" / "tools"))
import on_env

NAME = "opticnerve-oculix-qnx"
MASTER = ROOT / "docs" / "codelab" / f"{NAME}.md"


def checkout():
    on_env.load()
    return Path(os.environ.get("ON_CODELAB_DIR") or Path.home() / "src" / "codelabs")


def copy_in(base):
    return base / "markdown" / NAME / f"{NAME}.md"


def images():
    """The images the master shows by a bare file name, in order."""
    found = re.findall(r"!\[[^\]]*\]\(([\w.-]+\.(?:png|jpg|gif))\)", MASTER.read_text(encoding="utf-8"))
    return list(dict.fromkeys(found))


def main():
    args = sys.argv[1:]
    if args not in ([], ["--check"]):
        sys.exit(__doc__)
    base = checkout()
    if not (base / "markdown").is_dir():
        print(f"no qnx/codelabs checkout at {base} (set ON_CODELAB_DIR)")
        sys.exit(2)
    # compared and written with LF line ends: a checkout with core.autocrlf (Windows) gives either file CRLF ones
    master, copy = MASTER.read_bytes().replace(b"\r\n", b"\n"), copy_in(base)
    same = copy.is_file() and copy.read_bytes().replace(b"\r\n", b"\n") == master
    pictures = [(MASTER.parent / n, copy.parent / n) for n in images()]
    differ = [(a, b) for a, b in pictures if not b.is_file() or b.read_bytes() != a.read_bytes()]
    if args == ["--check"]:
        print(f"{copy}: {'the same as' if same else 'differs from'} {MASTER}")
        for a, b in differ:
            print(f"{b}: {'differs from' if b.is_file() else 'missing, the master shows'} {a}")
        sys.exit(0 if same and not differ else 1)
    if same and not differ:
        print(f"{copy} and its {len(pictures)} images are already the same as the master's")
        return
    copy.parent.mkdir(parents=True, exist_ok=True)
    if not same:
        copy.write_bytes(master)
        print(f"copied {MASTER} to {copy}, SHA-256 {hashlib.sha256(master).hexdigest()}")
    for a, b in differ:
        data = a.read_bytes()
        b.write_bytes(data)
        print(f"copied {a} to {b}, SHA-256 {hashlib.sha256(data).hexdigest()}")
    print(f"next, in {base}: git diff, commit and push the branch {NAME} (the codelab's pull request)")


if __name__ == "__main__":
    main()
