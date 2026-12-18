#!/usr/bin/env python3
"""Verify the offline dashboard fixtures and localhost-only service."""

from __future__ import annotations

import gzip
import json
import struct
import tempfile
import threading
import unittest
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from offline_demo import OfflineDemoHandler, build_site


class OfflineDemoTests(unittest.TestCase):
    def test_build_creates_browser_ready_synthetic_products(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            site = Path(temporary)
            build_site(site)

            html = (site / "index.html").read_text(encoding="utf-8")
            self.assertIn('src="vendor/leaflet-1.9.4.js"', html)
            self.assertIn('src="vendor/chartjs-4.4.7.umd.min.js"', html)
            self.assertIn('src="cube-storage.js?v=offline-demo-1"', html)
            self.assertIn('src="model/synoptic.png"', html)
            self.assertIn("connect-src 'self'", html)
            self.assertNotIn("upgrade-insecure-requests", html)
            self.assertNotIn("https://unpkg.com/leaflet", html)
            self.assertNotIn("https://cdn.jsdelivr.net/npm/chart.js", html)

            satellite = json.loads((site / "satellite" / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual(satellite["backend"], "offline-toy")
            for product in satellite["products"].values():
                image = site / "satellite" / product["file"]
                self.assertTrue(image.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

            model = json.loads((site / "model" / "latest.json").read_text(encoding="utf-8"))["interactive"]
            self.assertGreaterEqual(len(model["layers"]), 5)
            self.assertEqual([step["forecast_hour"] for step in model["timeline"]["steps"]], [0, 3])
            self.assertEqual(
                {layer["kind"] for layer in model["layers"]},
                {"satellite", "raster", "contours", "vectors"},
            )
            for field in model["fields"].values():
                grid_path = site / field["grid_file"]
                values = struct.unpack("<1116f", gzip.decompress(grid_path.read_bytes()))
                self.assertTrue(all(value == value for value in values))
            for layer in model["layers"]:
                if layer["file"].endswith(".geojson"):
                    geometry = json.loads((site / layer["file"]).read_text(encoding="utf-8"))
                    self.assertEqual(geometry["type"], "FeatureCollection")

    def test_local_api_returns_synthetic_data_and_no_cloud_archive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            site = Path(temporary)
            build_site(site)
            server = ThreadingHTTPServer(
                ("127.0.0.1", 0),
                partial(OfflineDemoHandler, directory=str(site)),
            )
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                with urlopen(f"{base}/config.js", timeout=2) as response:
                    config = response.read().decode("utf-8")
                self.assertIn("offlineDemo: true", config)
                with urlopen(f"{base}/api/v1/history?limit=2", timeout=2) as response:
                    history = json.load(response)
                self.assertEqual(len(history["readings"]), 2)
                self.assertEqual(history["readings"][-1]["device_id"], "sensor-node-01")
                with urlopen(f"{base}/favicon.ico", timeout=2) as response:
                    self.assertEqual(response.status, 204)
                try:
                    urlopen(f"{base}/api/v1/model-cube/latest.json", timeout=2)
                except HTTPError as error:
                    self.assertEqual(error.code, 503)
                    error.close()
                else:
                    self.fail("The local demo must not pretend to contain the private model archive.")
            finally:
                server.shutdown()
                thread.join(timeout=3)
                server.server_close()


if __name__ == "__main__":
    unittest.main()
