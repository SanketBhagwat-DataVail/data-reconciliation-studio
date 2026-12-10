"""Build the app bundle in app/: frontend -> app/static, engine package -> app/recon_engine,
example configs -> app/seed_configs. Run before `databricks bundle deploy`.

    python scripts/build_app.py [--skip-frontend]
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"


def copy_tree(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--skip-frontend", action="store_true")
    args = p.parse_args()

    if not args.skip_frontend:
        npm = shutil.which("npm")
        if not npm:
            print("npm not found", file=sys.stderr)
            return 1
        fe = APP / "frontend"
        if not (fe / "node_modules").exists():
            subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=fe, check=True)
        subprocess.run([npm, "run", "build"], cwd=fe, check=True)

    copy_tree(ROOT / "src" / "recon_engine", APP / "recon_engine")
    seed = APP / "seed_configs"
    if seed.exists():
        shutil.rmtree(seed)
    seed.mkdir()
    for f in sorted((ROOT / "configs").glob("*.json")):
        shutil.copyfile(f, seed / f.name)  # byte copy: hashes must match the runner's
    print("app bundle ready in", APP)
    return 0


if __name__ == "__main__":
    sys.exit(main())
