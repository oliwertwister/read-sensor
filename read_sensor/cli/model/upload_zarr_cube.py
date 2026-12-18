#!/usr/bin/env python3
"""Upload an immutable Zarr run to the read-sensor Worker R2 gateway."""
from __future__ import annotations

import concurrent.futures
import json
import mimetypes
import os
from datetime import datetime
from pathlib import Path
from typing import Annotated
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import typer

app = typer.Typer(rich_markup_mode=None)

MAX_RUN_BYTES = 120 * 1024 * 1024
MAX_OBJECTS_PER_RUN = 2000
STANDARD_RUN_HOURS = {0, 6, 12, 18}


def put(url: str, token: str, path: str, data: bytes, content_type: str) -> tuple[str, int]:
    endpoint = url.rstrip("/") + "/" + "/".join(quote(part, safe="._=-") for part in path.split("/"))
    request = Request(endpoint, data=data, method="PUT", headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": content_type,
        "User-Agent": "read-sensor-zarr-publisher/1.0",
    })
    try:
        with urlopen(request, timeout=120) as response:
            return path, response.status
    except HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Upload failed for {path}: HTTP {error.code}: {body}") from error


def read_prefix(upload_url: str) -> str:
    marker = "/api/v1/model-cube-upload"
    if marker not in upload_url:
        raise RuntimeError("MODEL_CUBE_UPLOAD_URL must use the Worker model-cube-upload route")
    return upload_url.replace(marker, "/api/v1/model-cube", 1).rstrip("/")


def get_latest(upload_url: str) -> dict | None:
    request = Request(read_prefix(upload_url) + "/latest.json", headers={
        "User-Agent": "read-sensor-zarr-publisher/1.0",
        "Cache-Control": "no-cache",
    })
    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code == 404:
            return None
        raise RuntimeError(f"Could not read R2 latest pointer: HTTP {error.code}") from error


def validate_run(manifest: dict) -> datetime:
    run = datetime.fromisoformat(str(manifest["run_at"]).replace("Z", "+00:00"))
    if run.minute or run.second or run.microsecond or run.hour not in STANDARD_RUN_HOURS:
        raise RuntimeError(f"Refusing non-standard ICON run timestamp: {manifest['run_at']}")
    return run


def content_type(path: Path) -> str:
    if path.name.endswith(".json") or path.name == "zarr.json":
        return "application/json"
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


@app.command()
def main(
    cube: Annotated[Path, typer.Option()] = Path("model/output/cube.zarr"),
    manifest: Annotated[Path, typer.Option()] = Path("model/output/cube-manifest.json"),
    workers: Annotated[str, typer.Option(metavar="INTEGER")] = "8",
) -> None:
    try:
        worker_count = int(workers)
    except ValueError:
        typer.echo(f"invalid int value: {workers!r}", err=True)
        raise typer.Exit(code=2) from None

    base_url = os.environ.get("MODEL_CUBE_UPLOAD_URL", "").strip()
    token = os.environ.get("MODEL_UPLOAD_TOKEN", "").strip()
    if not base_url or not token:
        print("Zarr R2 upload skipped: MODEL_CUBE_UPLOAD_URL / MODEL_UPLOAD_TOKEN not configured")
        return

    manifest_path = manifest
    if not cube.is_dir() or not manifest_path.is_file():
        raise SystemExit("Zarr cube or manifest missing")
    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    validate_run(manifest_data)
    latest = get_latest(base_url)
    if latest and latest.get("run_at") == manifest_data.get("run_at"):
        print(f"Zarr R2 upload skipped: run {manifest_data['run_at']} is already published")
        return
    run_key = manifest_data["run_at"].replace("-", "").replace(":", "")

    objects: list[tuple[str, Path]] = []
    for path in cube.rglob("*"):
        if path.is_file():
            relative = path.relative_to(cube).as_posix()
            objects.append((f"runs/{run_key}/cube.zarr/{relative}", path))
    objects.append((f"runs/{run_key}/cube-manifest.json", manifest_path))

    total_bytes = sum(path.stat().st_size for _, path in objects)
    if len(objects) > MAX_OBJECTS_PER_RUN:
        raise RuntimeError(f"Refusing {len(objects)} objects; per-run safety limit is {MAX_OBJECTS_PER_RUN}")
    if total_bytes > MAX_RUN_BYTES:
        raise RuntimeError(
            f"Refusing {total_bytes / 1024 / 1024:.1f} MiB cube; "
            f"per-run safety limit is {MAX_RUN_BYTES / 1024 / 1024:.0f} MiB"
        )
    preflight_url = base_url.rstrip("/").replace("/api/v1/model-cube-upload", "/api/v1/model-cube-upload-preflight")
    preflight_url += f"?run_bytes={total_bytes}&run_objects={len(objects)}"
    preflight_request = Request(preflight_url, data=b"", method="POST", headers={
        "Authorization": f"Bearer {token}",
        "User-Agent": "read-sensor-zarr-publisher/1.0",
    })
    try:
        with urlopen(preflight_request, timeout=120) as response:
            budget = json.load(response)
    except HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"R2 storage preflight refused upload: HTTP {error.code}: {body}") from error
    print(
        f"Uploading {len(objects)} immutable objects / {total_bytes / 1024 / 1024:.1f} MiB for {run_key}; "
        f"R2 projected {budget['projected_bytes'] / 1024 / 1024 / 1024:.2f} GiB / "
        f"{budget['safety_ceiling_bytes'] / 1024 / 1024 / 1024:.0f} GiB project ceiling"
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(worker_count, 16))) as pool:
        futures = [pool.submit(put, base_url, token, key, path.read_bytes(), content_type(path)) for key, path in objects]
        for future in concurrent.futures.as_completed(futures):
            key, status = future.result()
            if status not in (200, 201):
                raise RuntimeError(f"Unexpected upload status {status} for {key}")

    latest = {
        "version": 1,
        "run_at": manifest_data["run_at"],
        "cube_url": f"runs/{run_key}/cube.zarr",
        "manifest_url": f"runs/{run_key}/cube-manifest.json",
        "shape": manifest_data["shape"],
        "variables": manifest_data["variables"],
    }
    payload = (json.dumps(latest, indent=2, sort_keys=True) + "\n").encode()
    put(base_url, token, "latest.json", payload, "application/json")
    print(f"Published latest.json -> {latest['cube_url']}")


if __name__ == "__main__":
    app()
