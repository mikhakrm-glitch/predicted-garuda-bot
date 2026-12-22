"""Persistent Windows launcher for the predicted-crypto-race-01 trading daemon."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def resolve_commit8(repo_dir: Path) -> str:
    env_c8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if len(env_c8) == 8:
        return env_c8
    out = subprocess.check_output(["git", "rev-parse", "--short=8", "HEAD"], cwd=str(repo_dir), text=True).strip().lower()
    return out[:8]


def main() -> int:
    secrets_dir = Path(os.environ.get("PREDICTED_SECRETS_DIR", r"d:\makefun\predicted-race-01-secrets"))
    secrets_dir.mkdir(parents=True, exist_ok=True)
    os.environ["PREDICTED_SECRETS_DIR"] = str(secrets_dir)
    if not os.environ.get("RACE_COMMIT8"):
        os.environ["RACE_COMMIT8"] = resolve_commit8(ROOT_DIR)

    from bot.trader import main as trader_main

    return trader_main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
