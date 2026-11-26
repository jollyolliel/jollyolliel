"""Validate a plugin in a throwaway process: python -m jarvisd.plugincheck <file>.

Prints a JSON report. (Not a security sandbox - it only isolates import-time
crashes and hangs from the real server.)"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import builtin  # noqa: F401  - so name collisions with built-ins are caught
from .toolkit import check_plugin_file


def main(argv: list[str]) -> int:
    print(json.dumps(check_plugin_file(Path(argv[1]))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
