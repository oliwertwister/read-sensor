#!/usr/bin/env python3
"""Smoke tests for Typer command-line tools requiring model dependencies."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMMANDS = (
    ("model/render_icon_products.py", "--time-radius"),
    ("model/render_icon_synoptic.py", "--satellite-meta"),
    ("model/upload_zarr_cube.py", "--workers"),
    ("satellite/render_satellite.py", "--output"),
)
MODULES = (
    ("read_sensor.cli.model.render_icon_products", "--time-radius"),
    ("read_sensor.cli.model.render_icon_synoptic", "--satellite-meta"),
    ("read_sensor.cli.model.upload_zarr_cube", "--workers"),
    ("read_sensor.cli.satellite.render_satellite", "--output"),
)


class ModelCliTests(unittest.TestCase):
    def test_help_lists_existing_options(self) -> None:
        for script, option in COMMANDS:
            with self.subTest(script=script):
                result = subprocess.run(
                    [sys.executable, script, "--help"],
                    cwd=ROOT,
                    capture_output=True,
                    check=False,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(option, result.stdout)

        for module, option in MODULES:
            with self.subTest(module=module):
                result = subprocess.run(
                    [sys.executable, "-m", module, "--help"],
                    cwd=ROOT,
                    capture_output=True,
                    check=False,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(option, result.stdout)

    def test_time_radius_retains_its_range_validation(self) -> None:
        result = subprocess.run(
            [sys.executable, "model/render_icon_products.py", "--time-radius", "5"],
            cwd=ROOT,
            capture_output=True,
            check=False,
            text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("--time-radius must be between 0 and 4", result.stderr)

        non_integer = subprocess.run(
            [sys.executable, "model/render_icon_products.py", "--time-radius", "2.0"],
            cwd=ROOT,
            capture_output=True,
            check=False,
            text=True,
        )
        self.assertEqual(non_integer.returncode, 2)

    def test_upload_workers_keeps_argparse_integer_semantics(self) -> None:
        result = subprocess.run(
            [sys.executable, "model/upload_zarr_cube.py", "--workers", "2.0"],
            cwd=ROOT,
            capture_output=True,
            check=False,
            text=True,
        )
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
