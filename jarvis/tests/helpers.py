import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from jarvisd.config import Config  # noqa: E402


class HomeCase(unittest.TestCase):
    """Each test gets a private JARVIS_HOME and a fake claude binary."""
    env_extra: dict = {}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        env = {"JARVIS_HOME": str(self.tmp / "home"), "JARVIS_CLAUDE_BIN": str(HERE / "fake_claude.py"),
               "JARVIS_TOKEN": "t0k", "JARVIS_TZ": "UTC", "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"),
               "JARVIS_SELF_MOD": "approve", "JARVIS_PORT": "0", "JARVIS_HOST": "127.0.0.1",
               "JARVIS_STT": "", "JARVIS_TTS": "", **self.env_extra}
        p = mock.patch.dict(os.environ, env, clear=False)
        p.start()
        self.addCleanup(p.stop)
        self.cfg = Config.load()
        self.cfg.ensure_dirs()
