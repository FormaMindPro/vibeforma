#!/usr/bin/env python
"""Build app/tinyasr/tinyasr.dll from a pinned commit of dkaraush/tinyasr.

Uses a sparse git clone (src/ + include/ + Cargo.toml + LICENSE only, skipping
the ~1.4 GB models/ directory) and compiles a standalone Windows cdylib with
zero external runtime dependencies.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

UPSTREAM_REPO = "https://github.com/dkaraush/tinyasr.git"
PINNED_COMMIT = "c2e03f26442ab2e4b9e14c3919a85eede2f86d84"
ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "app" / "tinyasr"


def _run(cmd: list[str], cwd: Path | None = None) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=str(cwd) if cwd else None, check=True)


def build(work_dir: Path, commit: str, out_dir: Path, target: str | None) -> Path:
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.parent.mkdir(parents=True, exist_ok=True)
    _run([
        "git", "clone", "--depth", "1", "--filter=blob:none", "--sparse",
        UPSTREAM_REPO, str(work_dir),
    ])
    _run(["git", "sparse-checkout", "set", "src", "include"], cwd=work_dir)
    if commit:
        _run(["git", "fetch", "--depth", "1", "origin", commit], cwd=work_dir)
        _run(["git", "checkout", commit], cwd=work_dir)

    cargo_toml = work_dir / "Cargo.toml"
    text = cargo_toml.read_text(encoding="utf-8")
    patched = text.replace(
        'crate-type = ["rlib", "staticlib"]',
        'crate-type = ["cdylib"]',
    )
    if patched == text and '"cdylib"' not in text:
        raise RuntimeError("Could not patch crate-type to cdylib in Cargo.toml")
    cargo_toml.write_text(patched, encoding="utf-8")

    cmd = ["cargo", "build", "--release", "--features", "c-api"]
    if target:
        cmd.extend(["--target", target])
    _run(cmd, cwd=work_dir)

    rel_dir = (
        work_dir / "target" / target / "release"
        if target else work_dir / "target" / "release"
    )
    dll = rel_dir / "tinyasr.dll"
    if not dll.is_file():
        raise FileNotFoundError(f"Expected {dll} was not produced")

    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(dll, out_dir / "tinyasr.dll")
    shutil.copy2(work_dir / "LICENSE", out_dir / "LICENSE")
    shutil.copy2(work_dir / "include" / "tinyasr.h", out_dir / "tinyasr.h")
    print(f"Installed {out_dir / 'tinyasr.dll'} ({dll.stat().st_size} bytes)")
    return out_dir / "tinyasr.dll"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", default=PINNED_COMMIT)
    parser.add_argument("--target", default=None, help="Optional Rust target triple")
    parser.add_argument("--work-dir", default=None, help="Build directory")
    parser.add_argument("--out-dir", default=str(OUT_DIR))
    args = parser.parse_args(argv)

    if args.work_dir:
        build(Path(args.work_dir), args.commit, Path(args.out_dir), args.target)
    else:
        with tempfile.TemporaryDirectory(prefix="tinyasr-build-") as tmp:
            build(Path(tmp) / "src", args.commit, Path(args.out_dir), args.target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
