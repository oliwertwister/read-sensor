#!/usr/bin/env python3
"""Regression tests for the standard-library-only Typer command-line tools."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from typer.testing import CliRunner  # noqa: E402

import collector  # noqa: E402
from monitor import build_monitor  # noqa: E402
from satellite import manage_history  # noqa: E402
from scripts import offline_demo, verify  # noqa: E402
from synop import update_live, update_synop  # noqa: E402

runner = CliRunner()
PACKAGE_MODULES = (
    "read_sensor.cli.collector",
    "read_sensor.cli.monitor.build_monitor",
    "read_sensor.cli.monitor.run_with_metrics",
    "read_sensor.cli.satellite.manage_history",
    "read_sensor.cli.scripts.offline_demo",
    "read_sensor.cli.scripts.verify",
    "read_sensor.cli.synop.update_live",
    "read_sensor.cli.synop.update_synop",
)


class TyperCliTests(unittest.TestCase):
    def test_help_is_available_for_standard_library_commands(self) -> None:
        apps = (
            collector.app,
            offline_demo.app,
            verify.app,
            build_monitor.app,
            update_live.app,
            update_synop.app,
            manage_history.app,
        )
        for app in apps:
            with self.subTest(app=app):
                result = runner.invoke(app, ["--help"])
                self.assertEqual(result.exit_code, 0, result.output)

    def test_package_modules_are_runnable(self) -> None:
        for module in PACKAGE_MODULES:
            with self.subTest(module=module):
                result = subprocess.run(
                    [sys.executable, "-m", module, "--help"],
                    cwd=ROOT,
                    capture_output=True,
                    check=False,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_offline_demo_options_generate_only_to_requested_directory(self) -> None:
        with tempfile.TemporaryDirectory(prefix="read-sensor-cli-") as directory:
            site = Path(directory) / "site"
            result = runner.invoke(offline_demo.app, ["--site", str(site), "--generate-only"])

            self.assertEqual(result.exit_code, 0, result.output)
            self.assertTrue((site / "index.html").is_file())
            self.assertNotIn("http://127.0.0.1:", result.output)
            invalid_port = runner.invoke(
                offline_demo.app,
                ["--site", str(Path(directory) / "invalid"), "--port", "1.5", "--generate-only"],
            )
            self.assertEqual(invalid_port.exit_code, 2)
            self.assertFalse((Path(directory) / "invalid").exists())

    def test_verify_profile_choices_and_dispatch_are_preserved(self) -> None:
        with patch.object(verify, "portable_checks") as portable_checks:
            with patch.object(verify, "integration_checks") as integration_checks:
                result = runner.invoke(verify.app, ["--profile", "integration"])

        self.assertEqual(result.exit_code, 0, result.output)
        portable_checks.assert_not_called()
        integration_checks.assert_called_once_with()
        invalid = runner.invoke(verify.app, ["--profile", "unknown"])
        self.assertEqual(invalid.exit_code, 2)

    def test_history_subcommands_keep_required_values_and_strict_integer_checks(self) -> None:
        missing_url = runner.invoke(manage_history.app, ["hydrate"])
        self.assertEqual(missing_url.exit_code, 2)

        with tempfile.TemporaryDirectory(prefix="read-sensor-cli-") as directory:
            output = Path(directory) / "archive"
            out_of_range = runner.invoke(
                manage_history.app,
                ["archive", "--output", str(output), "--max-snapshots", "13"],
            )
            self.assertEqual(out_of_range.exit_code, 1)
            self.assertIn("--max-snapshots must be between 1 and 12", out_of_range.stderr)
            self.assertFalse(output.exists())

            non_integer = runner.invoke(
                manage_history.app,
                ["archive", "--output", str(output), "--max-snapshots", "2.0"],
            )
            self.assertEqual(non_integer.exit_code, 2)
            self.assertFalse(output.exists())

    def test_collector_sensor_only_option_does_not_load_configuration(self) -> None:
        with patch.object(collector, "cpu_temperature", return_value=18.5):
            result = runner.invoke(collector.app, ["--sensor-only"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(json.loads(result.stdout), {"cpu_c": 18.5})

    def test_monitor_forwards_command_and_preserves_its_exit_code(self) -> None:
        if importlib.util.find_spec("resource") is None:
            self.skipTest("resource usage metrics are unavailable on this platform")

        from monitor import run_with_metrics

        command = ["python", "script.py", "--option", "value"]
        with tempfile.TemporaryDirectory(prefix="read-sensor-cli-") as directory:
            completed = subprocess.CompletedProcess(command, 7)
            with patch.dict(os.environ, {"MONITOR_STEP_DIR": directory}):
                with patch.object(run_with_metrics.subprocess, "run", return_value=completed):
                    result = runner.invoke(
                        run_with_metrics.app,
                        ["--name", "CLI check", "--", *command],
                    )

            self.assertEqual(result.exit_code, 7, result.output)
            payload = json.loads((Path(directory) / "cli-check.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["command"], command)
            self.assertEqual(payload["exit_code"], 7)


if __name__ == "__main__":
    unittest.main()
