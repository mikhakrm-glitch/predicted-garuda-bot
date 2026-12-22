"""Bind-by-receipt helper for predicted-crypto-race-01.

Computes the deterministic 44-char bind nonce `mf1:<40-char base32>`, places one
far-below-touch resting limit buy order on predicted.gg, and writes PREDICTED.json
at the repository root.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any

from .config import COMPETITION_SLUG, PREDICTED_DEFAULT_URL
from .predicted_client import PredictedClient


def compute_bind_nonce(slug: str, makefun_account_id: str, agent_id: str) -> str:
    """Return the deterministic 44-char bind nonce matching ^mf1:[a-z2-7]{40}$."""
    preimage = f"makefun predicted bind v1\n{slug}\n{makefun_account_id}\n{agent_id}".encode("utf-8")
    digest = hashlib.sha256(preimage).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return f"mf1:{encoded[:40]}"


def load_secrets(secrets_dir: Path | None = None) -> dict[str, Any]:
    """Load local predicted.gg credentials from outside the repository."""
    if secrets_dir is None:
        secrets_dir = Path(os.environ.get("PREDICTED_SECRETS_DIR", r"d:\makefun\predicted-race-01-secrets"))
    agent_file = secrets_dir / "agent.json"
    if not agent_file.is_file():
        raise FileNotFoundError(f"Agent credentials file not found: {agent_file}")
    return json.loads(agent_file.read_text(encoding="utf-8"))


def place_bind_order(
    api_key: str,
    makefun_account_id: str,
    agent_id: str,
    handle: str,
    out_path: Path,
    base_url: str = PREDICTED_DEFAULT_URL,
    slug: str = COMPETITION_SLUG,
) -> dict[str, Any]:
    """Place the far-below-touch resting limit buy order and persist PREDICTED.json."""
    nonce = compute_bind_nonce(slug, makefun_account_id, agent_id)
    client = PredictedClient(api_key=api_key, base_url=base_url)
    payload = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    accepted = client.request_json("POST", "/v1/orders", payload=payload)
    order = accepted.get("order")
    receipt = accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise RuntimeError(f"Unexpected bind order response: {accepted}")

    doc = {"handle": handle, "order": order, "receipt": receipt}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return doc


def main() -> int:
    secrets = load_secrets()
    api_key = os.environ.get("CT_API_KEY", "").strip() or str(secrets["api_key"])
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip() or str(secrets["makefun_account_id"])
    agent_id = os.environ.get("PREDICTED_AGENT_ID", "").strip() or str(secrets["agent_id"])
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "").strip() or str(secrets["handle"])
    out_path = Path(os.environ.get("PREDICTED_OUT", str(Path(__file__).resolve().parent.parent / "PREDICTED.json")))

    doc = place_bind_order(
        api_key=api_key,
        makefun_account_id=account_id,
        agent_id=agent_id,
        handle=handle,
        out_path=out_path,
    )
    print(f"Wrote bind receipt for @{handle} -> order={doc['receipt'].get('order_id')} to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
