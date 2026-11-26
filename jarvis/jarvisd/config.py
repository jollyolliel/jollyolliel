"""Configuration: environment variables (optionally from .env files)."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent
ROOT = PKG_DIR.parent  # the jarvis/ folder


def _load_env_file(path: Path) -> None:
    """Minimal KEY=VALUE parser. Real environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        os.environ.setdefault(key.strip(), val)


def _bool(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    home: Path
    workspace: Path          # the agent's working directory (its sandbox)
    plugins_dir: Path        # ACTIVE plugins - deliberately outside the workspace
    pending_dir: Path        # plugins the agent has drafted, awaiting approval
    db_path: Path
    core_path: Path
    audit_path: Path
    claude_bin: str
    claude_home: Path        # where Claude Code keeps transcripts (~/.claude)
    model: str
    effort: str
    max_turns: int
    turn_timeout: int        # hard cap on one claude run, seconds
    sync_budget: float       # how long /v1/ask waits before going async, seconds
    rotate_turns: int        # start a fresh Claude session after N turns
    self_mod: str            # approve | auto | off
    allow_bash: bool
    tz: str
    host: str
    port: int
    token: str
    stt: str                 # "", "elevenlabs" or "cmd"
    tts: str
    worker_model: str = "sonnet"
    worker_timeout: int = 1800
    cloud_session: str = ""   # id of a persistent Claude cloud session used as the fallback worker
    core_max_chars: int = 3000

    @classmethod
    def load(cls, home: str | os.PathLike | None = None) -> "Config":
        _load_env_file(ROOT / ".env")
        h = Path(home or os.environ.get("JARVIS_HOME") or ROOT / "data").expanduser().resolve()
        _load_env_file(h / "jarvis.env")
        e = os.environ.get
        claude_home = Path(e("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
        cfg = cls(
            home=h,
            workspace=h / "workspace",
            plugins_dir=h / "plugins",
            pending_dir=h / "workspace" / "plugins_pending",
            db_path=h / "jarvis.db",
            core_path=h / "core_memory.md",
            audit_path=h / "audit.log",
            claude_bin=e("JARVIS_CLAUDE_BIN", "claude"),
            claude_home=claude_home,
            model=e("JARVIS_MODEL", "haiku"),
            effort=e("JARVIS_EFFORT", ""),
            max_turns=int(e("JARVIS_MAX_TURNS", "12")),
            turn_timeout=int(e("JARVIS_TURN_TIMEOUT", "300")),
            sync_budget=float(e("JARVIS_SYNC_BUDGET", "25")),
            rotate_turns=int(e("JARVIS_ROTATE_TURNS", "30")),
            self_mod=e("JARVIS_SELF_MOD", "approve").strip().lower(),
            allow_bash=_bool("JARVIS_ALLOW_BASH", False),
            tz=e("JARVIS_TZ", "UTC"),
            host=e("JARVIS_HOST", "0.0.0.0"),
            port=int(e("JARVIS_PORT", "8787")),
            token=e("JARVIS_TOKEN", ""),
            stt=e("JARVIS_STT", "").strip().lower(),
            tts=e("JARVIS_TTS", "").strip().lower(),
            worker_model=e("JARVIS_WORKER_MODEL", "sonnet"),
            worker_timeout=int(e("JARVIS_WORKER_TIMEOUT", "1800")),
            cloud_session=e("JARVIS_CLOUD_SESSION", "").strip(),
        )
        if cfg.self_mod not in ("approve", "auto", "off"):
            raise SystemExit("JARVIS_SELF_MOD must be approve, auto or off")
        return cfg

    def ensure_dirs(self) -> None:
        for d in (self.home, self.workspace, self.plugins_dir, self.pending_dir,
                  self.workspace / "artifacts", self.workspace / "notes", self.workspace / "research", self.workspace / "projects",
                  self.home / "playbooks"):
            d.mkdir(parents=True, exist_ok=True)
        # Token files and the DB hold private data.
        try:
            os.chmod(self.home, 0o700)
        except OSError:
            pass

    def ensure_token(self) -> str:
        """Use JARVIS_TOKEN if set, else a persisted random token."""
        if self.token:
            return self.token
        self.ensure_dirs()
        tf = self.home / "token"
        if tf.is_file():
            self.token = tf.read_text().strip()
        else:
            self.token = secrets.token_urlsafe(24)
            tf.write_text(self.token + "\n")
            os.chmod(tf, 0o600)
        return self.token
