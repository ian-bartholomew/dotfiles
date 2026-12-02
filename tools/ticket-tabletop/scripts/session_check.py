from __future__ import annotations

import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from tabletop_lib import SESSION_DIR_VAR, TabletopError, cli_main

ENV_VAR = SESSION_DIR_VAR
MESSAGE = "run this through the tabletop launcher"


def check(dir: str, env: dict) -> None:
    expected = env.get(ENV_VAR)
    real = os.path.realpath(dir)
    if not expected or expected != real or not (Path(real) / ".control" / "tabletop-settings.json").is_file():
        raise TabletopError(MESSAGE)


def main(argv: list) -> None:
    if len(argv) != 1:
        raise TabletopError("usage: session_check.py <dir>")
    check(argv[0], os.environ)
    print("ok")


if __name__ == "__main__":
    cli_main(main)
