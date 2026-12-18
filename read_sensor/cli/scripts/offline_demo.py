#!/usr/bin/env python3
"""Generate and serve a fully local dashboard backed by clearly synthetic data."""

from __future__ import annotations

import binascii
from functools import partial
import gzip
import json
import math
import re
import shutil
import struct
import zlib
from datetime import datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Annotated
from urllib.parse import parse_qs, urlsplit

import typer

app = typer.Typer(rich_markup_mode=None)

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SITE = ROOT / ".offline-demo"
STATIC_FILES = (
    "index.html",
    "app.js",
    "config.js",
    "cube-reader-worker.js",
    "cube-storage.js",
    "data-monitor.js",
    "geometry-loader.js",
    "geometry-ui.js",
    "leaflet.css",
    "model-map.js",
    "rar-worker.js",
    "style.css",
    "synop.js",
)
DEVICE = "sensor-node-01"
STATIONS = [
    {"wmo": "10384", "name": "Berlin demo station", "territory": "Germany", "region": "Europe", "lat": 52.52, "lon": 13.405, "elev_m": 35},
    {"wmo": "10147", "name": "Hamburg demo station", "territory": "Germany", "region": "Europe", "lat": 53.55, "lon": 9.99, "elev_m": 8},
    {"wmo": "10400", "name": "Munich demo station", "territory": "Germany", "region": "Europe", "lat": 48.14, "lon": 11.58, "elev_m": 520},
    {"wmo": "10637", "name": "Frankfurt demo station", "territory": "Germany", "region": "Europe", "lat": 50.11, "lon": 8.68, "elev_m": 112},
]
AIRPORTS = [
    {"id": "EDDB", "icao": "EDDB", "name": "Berlin Brandenburg", "city": "Berlin", "country": "Germany", "lat": 52.3667, "lon": 13.5033, "metar": True, "taf": True},
    {"id": "EDDF", "icao": "EDDF", "name": "Frankfurt Airport", "city": "Frankfurt", "country": "Germany", "lat": 50.0379, "lon": 8.5622, "metar": True, "taf": True},
    {"id": "EDDM", "icao": "EDDM", "name": "Munich Airport", "city": "Munich", "country": "Germany", "lat": 48.3538, "lon": 11.7861, "metar": True, "taf": True},
    {"id": "EDDH", "icao": "EDDH", "name": "Hamburg Airport", "city": "Hamburg", "country": "Germany", "lat": 53.6304, "lon": 9.9882, "metar": True, "taf": True},
]


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def png_chunk(kind: bytes, payload: bytes) -> bytes:
    data = kind + payload
    return struct.pack(">I", len(payload)) + data + struct.pack(">I", binascii.crc32(data) & 0xFFFFFFFF)


def write_toy_png(path: Path, product: str, step: int = 0) -> None:
    width, height = 256, 160
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            wave = (math.sin((x + step * 17) / 19) + math.cos((y - step * 9) / 13) + 2) / 4
            if product in {"geocolour", "geocolour-raw"}:
                color = (round(18 + 60 * wave), round(72 + 130 * wave), round(108 + 110 * wave), 225)
            elif product in {"ir105", "ir105-raw"}:
                color = (round(50 + 180 * wave), round(32 + 45 * wave), round(90 + 100 * (1 - wave)), 220)
            elif product == "synoptic":
                color = (round(35 + 160 * wave), round(75 + 120 * (1 - wave)), round(150 + 60 * wave), 190)
            else:
                color = (round(35 + 190 * wave), round(60 + 150 * (1 - wave)), round(105 + 100 * wave), 185)
            rows.extend(color)
    payload = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + png_chunk(b"IDAT", zlib.compress(bytes(rows), level=6))
        + png_chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def point_field(field: str, row: int, column: int, step: int) -> float:
    lat = 45 + row * 0.5
    lon = -10 + column * 0.5
    wave = math.sin((lat + step * 1.5) / 5) + math.cos((lon - step) / 6)
    if field == "t2m":
        return round(12 + wave * 4, 2)
    if field == "pmsl":
        return round(1012 + wave * 3, 2)
    if field == "wind":
        return round(4 + abs(wave) * 3, 2)
    if field == "precip":
        return round(max(0, wave + 0.8), 2)
    return round(265 + wave * 2, 2)


def write_geojson(path: Path, features: list[dict[str, object]]) -> None:
    write_json(path, {"type": "FeatureCollection", "features": features})


def toy_contours(field: str, step: int) -> list[dict[str, object]]:
    features = []
    for index in range(3):
        coords = [
            [-9 + point * 6, 46 + index * 3 + math.sin((point + step) / 2) * 1.2]
            for point in range(6)
        ]
        features.append({
            "type": "Feature",
            "properties": {"text": f"{field} demo line {index + 1}", "label": index == 1},
            "geometry": {"type": "LineString", "coordinates": coords},
        })
    return features


def toy_vectors(step: int) -> list[dict[str, object]]:
    features = []
    for row in range(4):
        for column in range(5):
            u = round(2 + row * 0.4, 1)
            v = round(1 + column * 0.3, 1)
            features.append({
                "type": "Feature",
                "properties": {"to_degrees": (45 + row * 22 + step * 10) % 360, "speed": round(math.hypot(u, v), 1), "u": u, "v": v},
                "geometry": {"type": "Point", "coordinates": [-8 + column * 7, 46 + row * 4]},
            })
    return features


def field_metadata(field: str, step: int, grid_root: Path) -> dict[str, object]:
    rows, columns = 31, 36
    values = [
        point_field(field, row, column, step)
        for row in range(rows)
        for column in range(columns)
    ]
    base = grid_root / "model" / "steps" / f"step-{step}"
    grid_file = base / f"{field}.f32.gz"
    grid_file.parent.mkdir(parents=True, exist_ok=True)
    packed = struct.pack(f"<{len(values)}f", *values)
    grid_file.write_bytes(gzip.compress(packed, mtime=0))
    ranges = {"t2m": [-5, 30], "pmsl": [1000, 1024], "wind": [0, 12], "precip": [0, 3], "temp_500": [250, 280]}
    labels = {"t2m": ("2 m air temperature", "°C"), "pmsl": ("Mean sea-level pressure", "hPa"), "wind": ("10 m wind speed", "m/s"), "precip": ("Accumulated precipitation", "mm"), "temp_500": ("500 hPa air temperature", "K")}
    label, unit = labels[field]
    return {
        "label": label,
        "unit": unit,
        "decimals": 1,
        "grid_file": str(grid_file.relative_to(grid_root)).replace("\\", "/"),
        "shape": [rows, columns],
        "lat_start": 45.0,
        "lat_step": 0.5,
        "lon_start": -10.0,
        "lon_step": 0.5,
        "range": ranges[field],
        "color_stops": [
            {"value": ranges[field][0], "color": "#2b6cb0"},
            {"value": sum(ranges[field]) / 2, "color": "#f6ad55"},
            {"value": ranges[field][1], "color": "#c53030"},
        ],
        "parameter": field,
        "description": "Synthetic values generated locally for interface development; not observations or a forecast.",
    }


def build_model(site: Path, now: datetime) -> None:
    model_dir = site / "model"
    satellite_dir = site / "satellite"
    model_dir.mkdir(parents=True, exist_ok=True)
    satellite_dir.mkdir(parents=True, exist_ok=True)
    for product in ("geocolour", "ir105", "geocolour-raw", "ir105-raw"):
        write_toy_png(satellite_dir / f"{product}.png", product)

    products = {
        "geocolour": {"title": "Synthetic colour image", "file": "geocolour.png", "observed_at": iso(now - timedelta(minutes=8)), "method": "Generated colour pattern · not satellite imagery"},
        "ir105": {"title": "Synthetic infrared image", "file": "ir105.png", "observed_at": iso(now - timedelta(minutes=8)), "method": "Generated temperature-like pattern · not a satellite measurement"},
    }
    write_json(satellite_dir / "latest.json", {
        "platform": "Synthetic local source",
        "instrument": "Toy renderer",
        "generated_at": iso(now),
        "nominal_cadence_minutes": 10,
        "backend": "offline-toy",
        "boundary_overlay": "Synthetic image generated from mathematical colour patterns.",
        "products": products,
    })
    write_json(satellite_dir / "history" / "index.json", {"snapshots": []})

    bounds = [[45, -10], [60, 25]]
    step_times = [now - timedelta(hours=3), now]
    timeline_steps = []
    step_dir = model_dir / "steps"
    for step, valid_at in enumerate(step_times):
        fields: dict[str, object] = {}
        layers: list[dict[str, object]] = []
        pressure_fields: dict[str, dict[str, str]] = {"500": {"temp": "temp_500"}}
        for field in ("t2m", "pmsl", "wind", "precip", "temp_500"):
            metadata = field_metadata(field, step, site)
            image_name = f"step-{step}-{field}.png"
            write_toy_png(model_dir / image_name, field, step)
            metadata["fill_file"] = f"model/{image_name}"
            fields[field] = metadata
            if field == "t2m":
                layers.append({
                    "id": "t2m_fill", "field": field, "kind": "raster", "label": "2 m air temperature · colour",
                    "group": "Surface fields", "file": f"model/{image_name}", "bounds": bounds,
                    "default": True, "opacity": 0.65,
                })
                contour_name = f"step-{step}-t2m-contours.geojson"
                write_geojson(model_dir / contour_name, toy_contours(field, step))
                layers.append({
                    "id": "t2m_contours", "field": field, "kind": "contours", "label": "2 m air temperature · lines",
                    "group": "Surface fields", "file": f"model/{contour_name}", "default": True,
                    "line_color": "#ffffff", "opacity": 0.9,
                })
            elif field == "pmsl":
                contour_name = f"step-{step}-pmsl-contours.geojson"
                write_geojson(model_dir / contour_name, toy_contours(field, step))
                layers.append({
                    "id": "pmsl_contours", "field": field, "kind": "contours", "label": "Mean sea-level pressure · lines",
                    "group": "Surface fields", "file": f"model/{contour_name}", "default": False,
                    "line_color": "#111827", "opacity": 0.9,
                })
            elif field == "wind":
                vector_name = f"step-{step}-wind-vectors.geojson"
                write_geojson(model_dir / vector_name, toy_vectors(step))
                layers.append({
                    "id": "wind_vectors", "field": field, "kind": "vectors", "label": "10 m wind · arrows",
                    "group": "Surface fields", "file": f"model/{vector_name}", "default": True, "opacity": 0.85,
                })
            elif field == "precip":
                layers.append({
                    "id": "precip_fill", "field": field, "kind": "raster", "label": "Accumulated precipitation · colour",
                    "group": "Surface fields", "file": f"model/step-{step}-precip.png", "bounds": bounds,
                    "default": False, "opacity": 0.55,
                })
            elif field == "temp_500":
                layers.append({
                    "id": "temp_500_fill", "field": field, "kind": "raster", "label": "500 hPa air temperature · colour",
                    "group": "Pressure-level fields", "file": f"model/{image_name}", "bounds": bounds,
                    "pressure_level_hpa": 500, "pressure_variable": "temp", "default": False, "opacity": 0.55,
                })

        for product_id, product in products.items():
            layers.insert(0, {
                "id": f"satellite_{product_id}", "kind": "satellite",
                "label": f"Synthetic image · {product['title']}", "group": "Synthetic image",
                "file": f"satellite/{product['file']}", "bounds": bounds,
                "default": product_id == "geocolour", "opacity": 0.6,
                "definition": "Toy raster generated locally. It is not real satellite data.",
            })
        meta = {
            "version": 1,
            "run_at": iso(now - timedelta(hours=3)),
            "forecast_hour": step * 3,
            "valid_at": iso(valid_at),
            "satellite_observed_at": iso(now - timedelta(minutes=8)),
            "bounds": bounds,
            "native_grid": {"shape": [31, 36], "spacing_degrees": 0.5},
            "sampling_modes": ["bilinear", "nearest"],
            "pressure_levels_hpa": [500],
            "default_pressure_level_hpa": 500,
            "pressure_fields": pressure_fields,
            "fields": fields,
            "layers": layers,
            "notes": {"fills": "Toy colour rasters; point values come from separate synthetic Float32 grids."},
        }
        meta_path = step_dir / f"step-{step}.json"
        write_json(meta_path, meta)
        timeline_steps.append({
            "forecast_hour": step * 3,
            "valid_at": iso(valid_at),
            "meta_file": f"model/steps/step-{step}.json",
        })

    write_toy_png(model_dir / "synoptic.png", "synoptic")
    timeline = {
        "version": 1,
        "run_at": iso(now - timedelta(hours=3)),
        "current_index": len(timeline_steps) - 1,
        "steps": timeline_steps,
        "dimensions": {"time": len(timeline_steps), "latitude": 31, "longitude": 36},
        "policy": "Synthetic steps for local interface testing; not forecast times.",
    }
    current = json.loads((model_dir / "steps" / f"step-{len(timeline_steps) - 1}.json").read_text(encoding="utf-8"))
    current["timeline"] = timeline
    root_meta = {
        "generated_at": iso(now),
        "run_at": iso(now - timedelta(hours=3)),
        "forecast_hour": 3,
        "valid_at": iso(now),
        "satellite_observed_at": iso(now - timedelta(minutes=8)),
        "grid_spacing_degrees": 0.5,
        "pressure_contour_interval_hpa": 4,
        "temperature_contour_interval_degrees_celsius": 4,
        "interactive": current,
    }
    write_json(model_dir / "latest.json", root_meta)
    write_json(model_dir / "timeline.json", timeline)


def build_site(site: Path) -> None:
    site.mkdir(parents=True, exist_ok=True)
    for filename in STATIC_FILES:
        shutil.copy2(ROOT / filename, site / filename)
    shutil.copytree(ROOT / "vendor", site / "vendor", dirs_exist_ok=True)
    shutil.copytree(ROOT / "scripts" / "offline-vendor", site / "vendor", dirs_exist_ok=True)

    html = (site / "index.html").read_text(encoding="utf-8")
    html = html.replace(
        '<link rel="stylesheet" href="style.css?v=diagnostics-monitor-1">',
        '<link rel="stylesheet" href="style.css?v=diagnostics-monitor-1">\n    <link rel="stylesheet" href="leaflet.css">',
        1,
    )
    leaflet_remote = '<script\n      src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"\n      integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo="\n      crossorigin="anonymous"\n    ></script>'
    html = html.replace(leaflet_remote, '<script src="vendor/leaflet-1.9.4.js"></script>', 1)
    html = html.replace(
        '<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js"></script>',
        '<script src="vendor/chartjs-4.4.7.umd.min.js"></script>',
        1,
    )
    html = html.replace('src="model/synoptic.webp"', 'src="model/synoptic.png"', 1)
    html = re.sub(
        r'(src="(?:app|cube-storage|model-map|data-monitor|synop|geometry-loader|geometry-ui)\.js)\?v=[^"]+',
        r"\1?v=offline-demo-1",
        html,
    )
    html, csp_count = re.subn(
        r'(<meta\s+http-equiv="Content-Security-Policy"\s+content=")[^"]+(")',
        r"\1default-src 'self'; base-uri 'self'; object-src 'none'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'\2",
        html,
        count=1,
    )
    if csp_count != 1:
        raise RuntimeError("Could not set the local-only content security policy")
    if "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" in html or "https://cdn.jsdelivr.net/npm/chart.js" in html:
        raise RuntimeError("Could not replace the remote browser libraries for the offline copy")
    (site / "index.html").write_text(html, encoding="utf-8")

    now = utc_now()
    build_model(site, now)
    synop_dir = site / "synop"
    synop_dir.mkdir(parents=True, exist_ok=True)
    observations = []
    for index, station in enumerate(STATIONS):
        observations.append({
            **station,
            "observation_time": iso(now - timedelta(minutes=6 + index * 7)),
            "temperature_c": round(12.4 - index * 1.3, 1),
            "raw": f"AAXX {now:%d%H} {station['wmo']} 11578 10124 20098 30012 40123 60001 80000=",
            "source": "synthetic local fixture",
        })
    write_json(synop_dir / "latest.json", {
        "generated_at": iso(now),
        "source": "Synthetic local fixture; not a station catalogue",
        "stations": STATIONS,
        "station_count": len(STATIONS),
    })
    write_json(synop_dir / "live.json", {
        "generated_at": iso(now),
        "source": "Synthetic local fixture; not live weather reports",
        "temperature_count": len(observations),
        "stations": observations,
    })

    write_json(site / "monitor" / "latest.json", {
        "generated_at": iso(now),
        "summary": {
            "pages_bytes": 1_500_000, "download_bytes": 0, "pipeline_wall_seconds": 0,
            "recorded_processing_seconds": 0, "peak_step_rss_mib": 0, "pages_files": 0,
            "cube_bytes": 0, "cube_objects": 0, "interactive_fields": 5,
            "interactive_layers": 8, "satellite_products": 2, "satellite_history_snapshots": 0,
            "failed_processing_steps": 0, "satellite_backend": "offline-toy",
        },
        "limits": {"pages_hard_bytes": 524288000, "pages_soft_target_bytes": 398458880, "r2_run_bytes": 125829120, "r2_objects_per_run": 2000, "r2_single_object_bytes": 67108864},
        "downloads": [], "processing_steps": [], "storage_by_type": [], "storage_by_area": [],
        "satellite_product_storage": [], "largest_files": [],
        "runner": {"logical_cpus": 1, "python": "local demo"},
        "deployment": {},
        "notes": ["Synthetic local demo metrics; not a production deployment report."],
    })

    demo_dir = site / "demo"
    demo_dir.mkdir(parents=True, exist_ok=True)
    write_toy_png(demo_dir / "offline-context.png", "context")
    (demo_dir / "model-chart.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="560" viewBox="0 0 1000 560">'
        '<rect width="1000" height="560" fill="#e8eef2"/>'
        '<path d="M80 420 C180 300 220 450 330 310 S500 380 620 220 S800 300 920 100" fill="none" stroke="#286c8e" stroke-width="8"/>'
        '<text x="60" y="70" font-family="sans-serif" font-size="32" fill="#243746">SYNTHETIC LOCAL ILLUSTRATION · NOT A FORECAST</text></svg>',
        encoding="utf-8",
    )
    write_geojson(demo_dir / "berlin-toy.geojson", [
        {
            "type": "Feature",
            "properties": {"name": f"Toy test region {index}", "data_status": "synthetic — not a real boundary"},
            "geometry": {"type": "Polygon", "coordinates": [[
                [13.35 + index * 0.025, 52.49],
                [13.38 + index * 0.025, 52.49],
                [13.39 + index * 0.025, 52.53],
                [13.36 + index * 0.025, 52.54],
                [13.35 + index * 0.025, 52.49],
            ]]},
        }
        for index in range(3)
    ])


def demo_readings(now: datetime, limit: int, since: str | None = None) -> list[dict[str, object]]:
    rows = []
    since_time = datetime.fromisoformat(since.replace("Z", "+00:00")) if since else None
    for index in range(288):
        recorded_at = now - timedelta(minutes=(287 - index) * 5)
        if since_time and recorded_at < since_time:
            continue
        rows.append({
            "device_id": DEVICE,
            "metric": "cpu_temperature",
            "value": round(46 + math.sin(index / 8) * 3 + math.cos(index / 21), 1),
            "unit": "C",
            "recorded_at": iso(recorded_at),
        })
    return rows[-limit:]


class OfflineDemoHandler(SimpleHTTPRequestHandler):
    server_version = "read-sensor-offline-demo/1.0"

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_json(self, payload: object, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        request = urlsplit(self.path)
        query = parse_qs(request.query)
        now = utc_now()
        route = request.path
        if route == "/config.js":
            body = (
                "window.READ_SENSOR_CONFIG = Object.freeze({"
                f"apiBase: {json.dumps(f'http://127.0.0.1:{self.server.server_port}')}, "
                f"defaultDevice: {json.dumps(DEVICE)}, defaultMetric: 'cpu_temperature', "
                "maxHistoryLimit: 10000, offlineDemo: true"
                "});"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if route == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if route == "/api/v1/devices":
            self.send_json({"devices": [{"device_id": DEVICE, "metric": "cpu_temperature", "label": "Synthetic local sensor"}]})
            return
        if route in {"/api/v1/history", "/api/v1/latest"}:
            readings = demo_readings(now, max(1, min(int(query.get("limit", ["500"])[0]), 10000)), query.get("since", [None])[0])
            if route.endswith("/latest"):
                self.send_json({"reading": readings[-1] if readings else None})
            else:
                self.send_json({"readings": readings, "count": len(readings)})
            return
        if route == "/api/v1/weather/forecast":
            self.send_json({
                "current": {
                    "time": iso(now),
                    "temperature_2m": 14.2,
                    "relative_humidity_2m": 67,
                    "wind_speed_10m": 12.4,
                    "weather_code": 2,
                },
                "demo": True,
            })
            return
        if route == "/api/v1/weather/airports":
            q = query.get("q", [""])[0].casefold()
            bbox = query.get("bbox", [None])[0]
            stations = AIRPORTS
            if q:
                stations = [station for station in stations if q in json.dumps(station).casefold()]
            if bbox:
                south, west, north, east = (float(part) for part in bbox.split(","))
                stations = [station for station in stations if south <= station["lat"] <= north and west <= station["lon"] <= east]
            self.send_json({"stations": stations, "demo": True})
            return
        if route == "/api/v1/weather/aviation":
            station_id = query.get("station", ["EDDB"])[0].upper()
            station = next((item for item in AIRPORTS if item["icao"] == station_id), AIRPORTS[0])
            epoch = int(now.timestamp())
            self.send_json({
                "station_info": station,
                "metar": {
                    "obsTime": epoch - 600, "temp": 14, "dewp": 9, "wdir": 240, "wspd": 8,
                    "wgst": 12, "visib": 10, "altim": 1013.2, "fltCat": "VFR",
                    "clouds": [{"cover": "SCT", "base": 2500}], "rawOb": "SYNTHETIC METAR · NOT AN OBSERVATION",
                },
                "taf": {
                    "issueTime": epoch, "validTimeFrom": epoch, "validTimeTo": epoch + 21600,
                    "rawTAF": "SYNTHETIC TAF · NOT A FORECAST",
                    "fcsts": [{"fcstChange": "BASE", "timeFrom": epoch, "timeTo": epoch + 10800, "wdir": 240, "wspd": 8, "visib": 10, "wxString": "NSW", "clouds": [{"cover": "SCT", "base": 2500}]}],
                },
                "demo": True,
            })
            return
        if route == "/api/v1/weather/synop":
            station_id = query.get("station", ["10384"])[0]
            station = next((item for item in STATIONS if item["wmo"] == station_id), STATIONS[0])
            self.send_json({
                **station,
                "observation_time": iso(now - timedelta(minutes=8)),
                "temperature_c": 12.4,
                "raw": f"AAXX {now:%d%H} {station['wmo']} 11578 10124 20098 30012 40123 60001 80000=",
                "source": "synthetic local fixture",
            })
            return
        if route == "/api/v1/model-runs":
            self.send_json({"version": 1, "count": 0, "runs": [], "reason": "offline_demo"})
            return
        if route == "/api/v1/model-cube/latest.json":
            self.send_json({"error": "No private archive in the local demo."}, 503)
            return
        if route.startswith("/api/v1/model-cube/"):
            self.send_json({"error": "Historical private archive is not included in the local demo."}, 404)
            return
        if route == "/satellite/latest.json":
            payload = json.loads((Path(self.directory) / "satellite" / "latest.json").read_text(encoding="utf-8"))
            payload["generated_at"] = iso(now)
            for product in payload["products"].values():
                product["observed_at"] = iso(now - timedelta(minutes=8))
            self.send_json(payload)
            return
        if route == "/model/latest.json":
            payload = json.loads((Path(self.directory) / "model" / "latest.json").read_text(encoding="utf-8"))
            payload["generated_at"] = iso(now)
            payload["valid_at"] = iso(now)
            payload["satellite_observed_at"] = iso(now - timedelta(minutes=8))
            payload["interactive"]["valid_at"] = iso(now)
            payload["interactive"]["satellite_observed_at"] = iso(now - timedelta(minutes=8))
            self.send_json(payload)
            return
        if route == "/synop/live.json":
            payload = json.loads((Path(self.directory) / "synop" / "live.json").read_text(encoding="utf-8"))
            payload["generated_at"] = iso(now)
            for index, station in enumerate(payload["stations"]):
                station["observation_time"] = iso(now - timedelta(minutes=6 + index * 7))
            self.send_json(payload)
            return
        if route == "/monitor/latest.json":
            payload = json.loads((Path(self.directory) / "monitor" / "latest.json").read_text(encoding="utf-8"))
            payload["generated_at"] = iso(now)
            self.send_json(payload)
            return
        super().do_GET()

    def log_message(self, format: str, *args: object) -> None:
        print(f"offline demo: {format % args}")


def serve(site: Path, port: int) -> None:
    server = ThreadingHTTPServer(
        ("127.0.0.1", port),
        partial(OfflineDemoHandler, directory=str(site)),
    )
    print(f"Offline toy dashboard: http://127.0.0.1:{server.server_port}/")
    print("No live API, external map tiles, or cloud credentials are used. Press Ctrl-C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping the local offline demo.")
    finally:
        server.server_close()


@app.command()
def main(
    site: Annotated[Path, typer.Option(help="generated local site directory (default: .offline-demo)")] = DEFAULT_SITE,
    port: Annotated[str, typer.Option(metavar="INTEGER", help="loopback HTTP port (default: 8765)")] = "8765",
    generate_only: Annotated[bool, typer.Option(help="generate fixtures without starting a local server")] = False,
) -> None:
    try:
        port_number = int(port)
    except ValueError:
        typer.echo(f"invalid int value: {port!r}", err=True)
        raise typer.Exit(code=2) from None

    site = site.expanduser().resolve()
    if site != DEFAULT_SITE and (site.is_relative_to(ROOT) or ROOT.is_relative_to(site)):
        typer.echo("--site must be the default .offline-demo folder or outside the repository", err=True)
        raise typer.Exit(code=2)
    build_site(site)
    print(f"Generated offline toy dashboard files in {site}")
    if not generate_only:
        serve(site, port_number)


if __name__ == "__main__":
    app()
