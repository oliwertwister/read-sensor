#!/usr/bin/env python3
"""Regression tests for the numerical cube writer's input contract."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import xarray as xr

from model.zarr_cube import IconZarrCubeWriter


def grids(shape: tuple[int, int]) -> dict[str, xr.DataArray]:
    names = ["t_2m", "pmsl", "relhum_2m", "clct", "tot_prec", "u_10m", "v_10m"]
    for level in (850,):
        names.extend((f"t_{level}", f"fi_{level}", f"rh_{level}", f"u_{level}", f"v_{level}"))
    return {
        name: xr.DataArray(np.ones(shape, dtype=np.float32))
        for name in names
    }


class ZarrCubeValidationTest(unittest.TestCase):
    def create_writer(self, path: Path) -> IconZarrCubeWriter:
        return IconZarrCubeWriter(
            path,
            run=datetime(2026, 9, 18, tzinfo=timezone.utc),
            leads=[0, 3],
            levels=(850,),
            lats=np.array([52.0, 51.0]),
            lons=np.array([13.0, 14.0]),
        )

    def test_invalid_coordinates_do_not_remove_existing_cube_data(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "cube.zarr"
            path.mkdir()
            marker = path / "preserve.txt"
            marker.write_text("existing", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "outside"):
                IconZarrCubeWriter(
                    path,
                    run=datetime(2026, 9, 18, tzinfo=timezone.utc),
                    leads=[0, 3],
                    levels=(850,),
                    lats=np.array([91.0, 90.0]),
                    lons=np.array([13.0, 14.0]),
                )
            self.assertEqual(marker.read_text(encoding="utf-8"), "existing")

    def test_write_time_checks_all_grids_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            writer = self.create_writer(Path(temporary) / "cube.zarr")
            payload = grids((2, 2))
            payload["v_850"] = xr.DataArray(np.ones((1, 2), dtype=np.float32))
            with self.assertRaisesRegex(ValueError, "shape"):
                writer.write_time(0, payload)
            self.assertTrue(np.isnan(writer.arrays["temperature_2m"][0, :, :]).all())

            payload["v_850"] = xr.DataArray(np.ones((2, 2), dtype=np.float32))
            writer.write_time(0, payload)
            np.testing.assert_array_equal(writer.arrays["temperature_2m"][0, :, :], 1.0)


if __name__ == "__main__":
    unittest.main()
