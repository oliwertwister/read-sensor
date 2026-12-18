#!/usr/bin/env python3
"""Compatibility entry point for local project verification."""

from pathlib import Path
import importlib
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_command = importlib.import_module("read_sensor.cli.scripts.verify")

if __name__ == "__main__":
    _command.app()
else:
    sys.modules[__name__] = _command
