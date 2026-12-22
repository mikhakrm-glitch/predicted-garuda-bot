"""Deterministic offline sandbox entrypoint for predicted-crypto-race-01.

Runs under Python 3.13 (`python3 -P -s /bot/main.py`) with zero network access
and copies /bot/PREDICTED.json to /output/PREDICTED.json with mode 0644.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys

BOT_DIR = Path(__file__).resolve().parent
if str(BOT_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_DIR))


def copy_predicted_receipt(bot_dir: Path, output_dir: Path) -> Path:
    """Copy PREDICTED.json from bot_dir to output_dir and ensure world-readable permissions."""
    src = bot_dir / "PREDICTED.json"
    if not src.is_file():
        raise FileNotFoundError(f"Missing bind receipt file: {src}")
    output_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(output_dir, 0o755)
    dst = output_dir / "PREDICTED.json"
    shutil.copyfile(src, dst)
    os.chmod(dst, 0o644)
    return dst


def main() -> int:
    os.umask(0o022)
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", str(BOT_DIR)))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    try:
        copy_predicted_receipt(bot_dir, output_dir)
    except (OSError, FileNotFoundError) as exc:
        print(f"Failed to stage PREDICTED.json: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
