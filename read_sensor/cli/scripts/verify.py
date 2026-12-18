#!/usr/bin/env python3
"""Cross-platform local validation for read-sensor.

This runner deliberately avoids shell syntax so the same command can be used on
macOS, Linux and Windows. Networked rendering/deployment remains outside this
script and is covered by the production GitHub Actions workflow.
"""

from __future__ import annotations

import ast
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Literal

import typer

ROOT = Path(__file__).resolve().parents[3]
app = typer.Typer(rich_markup_mode=None)

PYTHON_TESTS = (
    "synop/test_update_synop.py",
    "synop/test_update_live.py",
    "scripts/test_offline_demo.py",
    "scripts/test_typer_cli.py",
)

INTEGRATION_TESTS = (
    "model.test_metpy_diagnostics",
    "model.test_zarr_cube",
    "model.test_render_icon_synoptic",
    "satellite.test_render_satellite",
    "satellite.test_history",
    "scripts.test_typer_model_cli",
)

JAVASCRIPT_CHECKS = (
    "app.js",
    "model-map.js",
    "cube-storage.js",
    "cube-reader-worker.js",
    "data-monitor.js",
    "config.js",
    "geometry-loader.js",
    "geometry-ui.js",
    "synop.js",
    "rar-worker.js",
)


def command_label(command: list[str]) -> str:
    return " ".join(command)


def run(command: list[str], *, env: dict[str, str] | None = None) -> None:
    print(f"\n> {command_label(command)}", flush=True)
    subprocess.run(command, cwd=ROOT, env=env, check=True)


def tracked_python_files() -> list[Path]:
    output = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-files", "*.py"],
        text=True,
    )
    return [ROOT / line for line in output.splitlines() if line]


def check_python_syntax() -> None:
    files = tracked_python_files()
    for path in files:
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    print(f"python syntax: OK ({len(files)} tracked files)")


def portable_checks(*, require_node: bool) -> None:
    run([sys.executable, "scripts/check_docs.py"])
    run(["git", "diff", "--check"])
    check_python_syntax()

    for test in PYTHON_TESTS:
        run([sys.executable, test])

    node = shutil.which("node")
    if not node:
        if require_node:
            raise RuntimeError("Node.js is required for portable checks")
        print("Node.js not found; JavaScript checks skipped.")
        return

    for source in JAVASCRIPT_CHECKS:
        run([node, "--check", source])
    run([node, "synop/test_decode.js"])
    run([node, "--test", "worker/test/index.test.js", "worker/test/geometry-loader.test.js"])


def integration_checks() -> None:
    for test in INTEGRATION_TESTS:
        run([sys.executable, "-m", test])


@app.command()
def main(
    profile: Annotated[
        Literal["portable", "integration", "all"],
        typer.Option(
            help=(
                "portable = link/syntax checks, station updates, weather reports, and service tests; "
                "integration = offline weather-field calculations, forecast-download retry tests, "
                "model-cube input validation, and tests that preserve weather-satellite images "
                "after failed updates and limit saved-image history; all = both (integration needs packages from "
                "model/requirements-ci.txt)"
            )
        ),
    ] = "portable",
    allow_missing_node: Annotated[
        bool,
        typer.Option(help="do not fail portable checks when Node.js is unavailable"),
    ] = False,
) -> None:
    if profile in {"portable", "all"}:
        portable_checks(require_node=not allow_missing_node)
    if profile in {"integration", "all"}:
        integration_checks()

    print(f"\nverification profile '{profile}': OK")


if __name__ == "__main__":
    app()
