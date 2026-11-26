"""Append-only audit log of everything Jarvis does that leaves its own sandbox."""
from __future__ import annotations

import json
import time

from .config import Config


def audit(cfg: Config, action: str, **detail) -> None:
    try:
        cfg.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with cfg.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": round(time.time(), 1), "action": action, **detail},
                                ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass
