#!/usr/bin/env python3
"""Build static + interactive ICON-EU products for the Leaflet dashboard."""

from __future__ import annotations

import gzip
import json
import math
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import metpy.calc as mpcalc
from metpy.units import units
from PIL import Image
import xarray as xr

import typer

from . import render_icon_synoptic as syn
from model.zarr_cube import IconZarrCubeWriter

app = typer.Typer(rich_markup_mode=None)


FIELD_SPECS = {
    "t_2m": {"directory": "t_2m", "kind": "single-level", "variable": "T_2M"},
    "pmsl": {"directory": "pmsl", "kind": "single-level", "variable": "PMSL"},
    "u_10m": {"directory": "u_10m", "kind": "single-level", "variable": "U_10M"},
    "v_10m": {"directory": "v_10m", "kind": "single-level", "variable": "V_10M"},
    "relhum_2m": {"directory": "relhum_2m", "kind": "single-level", "variable": "RELHUM_2M"},
    "clct": {"directory": "clct", "kind": "single-level", "variable": "CLCT"},
    "tot_prec": {"directory": "tot_prec", "kind": "single-level", "variable": "TOT_PREC"},
    "t_850": {"directory": "t", "kind": "pressure-level", "level": "850", "variable": "T"},
    "t_700": {"directory": "t", "kind": "pressure-level", "level": "700", "variable": "T"},
    "t_500": {"directory": "t", "kind": "pressure-level", "level": "500", "variable": "T"},
    "fi_850": {"directory": "fi", "kind": "pressure-level", "level": "850", "variable": "FI"},
    "fi_700": {"directory": "fi", "kind": "pressure-level", "level": "700", "variable": "FI"},
    "fi_500": {"directory": "fi", "kind": "pressure-level", "level": "500", "variable": "FI"},
    "rh_850": {"directory": "relhum", "kind": "pressure-level", "level": "850", "variable": "RELHUM"},
    "rh_700": {"directory": "relhum", "kind": "pressure-level", "level": "700", "variable": "RELHUM"},
    "rh_500": {"directory": "relhum", "kind": "pressure-level", "level": "500", "variable": "RELHUM"},
    "u_850": {"directory": "u", "kind": "pressure-level", "level": "850", "variable": "U"},
    "u_700": {"directory": "u", "kind": "pressure-level", "level": "700", "variable": "U"},
    "u_500": {"directory": "u", "kind": "pressure-level", "level": "500", "variable": "U"},
    "v_850": {"directory": "v", "kind": "pressure-level", "level": "850", "variable": "V"},
    "v_700": {"directory": "v", "kind": "pressure-level", "level": "700", "variable": "V"},
    "v_500": {"directory": "v", "kind": "pressure-level", "level": "500", "variable": "V"},
}

FILE_RE = re.compile(
    r'href="(icon-eu_europe_regular-lat-lon_(single-level|pressure-level)_'
    r'(\d{10})_(\d{3})(?:_(\d+))?_([A-Z0-9_.]+)\.grib2\.bz2)"'
)

DISPLAY_SPECS = {
    "t2m": {
        "label": "2 m temperature", "unit": "degrees_celsius", "cmap": "coolwarm",
        "vmin": -20.0, "vmax": 40.0, "contours": list(np.arange(-40, 44, 4)),
        "line_color": "#101010", "decimals": 1, "label_every": 8,
    },
    "pmsl": {
        "label": "Mean sea-level pressure", "unit": "hPa", "cmap": "viridis",
        "vmin": 960.0, "vmax": 1040.0, "contours": list(np.arange(940, 1061, 4)),
        "line_color": "#ffffff", "decimals": 1, "label_every": 8,
    },
    "rh2m": {
        "label": "2 m relative humidity", "unit": "%", "cmap": "YlGnBu",
        "vmin": 0.0, "vmax": 100.0, "contours": [20, 40, 60, 80, 90, 100],
        "line_color": "#166b8f", "decimals": 0,
    },
    "dewpoint2m": {
        "label": "2 m dew point", "unit": "degrees_celsius", "cmap": "coolwarm",
        "vmin": -25.0, "vmax": 25.0, "contours": list(np.arange(-30, 31, 5)),
        "line_color": "#8b4513", "decimals": 1, "label_every": 10,
    },
    "cloud": {
        "label": "Total cloud cover", "unit": "%", "cmap": "Greys",
        "vmin": 0.0, "vmax": 100.0, "contours": [],
        "line_color": "#555555", "decimals": 0,
    },
    "precip": {
        "label": "Accumulated precipitation", "unit": "mm", "cmap": "Blues",
        "vmin": 0.0, "vmax": 30.0, "contours": [],
        "line_color": "#1261a0", "decimals": 1,
    },

    "wind": {
        "label": "10 m wind speed", "unit": "m/s", "cmap": "plasma",
        "vmin": 0.0, "vmax": 25.0, "contours": [5, 10, 15, 20, 25, 30],
        "line_color": "#9b4f00", "decimals": 1,
    },
}

PARAMETER_INFO = {
    "t2m": {
        "definition": "Air temperature 2 m above the model surface.",
        "method": "Direct DWD ICON-EU T_2M GRIB2; decoded with xarray/cfgrib and converted from kelvin to °C.",
    },
    "pmsl": {
        "definition": "Atmospheric pressure reduced to mean sea level so locations at different elevations can be compared.",
        "method": "Direct DWD ICON-EU PMSL GRIB2; decoded with xarray/cfgrib and converted from Pa to hPa.",
    },
    "rh2m": {
        "definition": "Relative humidity is the amount of water vapour relative to saturation at the same temperature, expressed as a percentage.",
        "method": "Direct DWD ICON-EU RELHUM_2M GRIB2; decoded with xarray/cfgrib.",
    },
    "dewpoint2m": {
        "definition": "The temperature to which air must be cooled, at constant pressure and water-vapour content, to reach saturation (100% relative humidity).",
        "method": "Derived from DWD T_2M and RELHUM_2M with MetPy dewpoint_from_relative_humidity(); output converted to °C.",
    },
    "cloud": {
        "definition": "Total cloud cover is the fraction of the sky/model column covered by cloud, expressed as a percentage.",
        "method": "Direct DWD ICON-EU CLCT GRIB2; decoded with xarray/cfgrib.",
    },
    "precip": {
        "definition": "Total precipitation accumulated from model initialization to the selected valid time, expressed as liquid-water equivalent.",
        "method": "Direct DWD ICON-EU TOT_PREC GRIB2; decoded with xarray/cfgrib.",
    },
    "wind": {
        "definition": "Horizontal wind speed 10 m above the surface.",
        "method": "Derived from direct DWD U_10M and V_10M GRIB2 components with NumPy hypot(u, v).",
    },
}

PRESSURE_PARAMETER_INFO = {
    "temp": {
        "definition": "Air temperature on the selected constant-pressure surface.",
        "method": "Direct DWD ICON-EU pressure-level T GRIB2; decoded with xarray/cfgrib and converted from kelvin to °C.",
    },
    "z": {
        "definition": "Geopotential height is the height of a pressure surface expressed using geopotential; shown here in decametres.",
        "method": "Derived from direct DWD ICON-EU FI geopotential using FI / 9.80665 / 10 to obtain decametres.",
    },
    "rh": {
        "definition": "Relative humidity on the selected pressure surface, relative to saturation at the local temperature.",
        "method": "Direct DWD ICON-EU pressure-level RELHUM GRIB2; decoded with xarray/cfgrib.",
    },
    "wind": {
        "definition": "Magnitude of the horizontal wind vector on the selected pressure surface.",
        "method": "Derived from direct DWD pressure-level U and V components with NumPy hypot(u, v); vectors use the original components.",
    },
    "theta": {
        "definition": "Potential temperature is the temperature an air parcel would have if brought dry-adiabatically to 1000 hPa.",
        "method": "Calculated from pressure-level temperature with MetPy potential_temperature().",
    },
    "vorticity": {
        "definition": "Relative vorticity measures local rotation of the horizontal wind field; positive values are cyclonic in the Northern Hemisphere.",
        "method": "Calculated from DWD pressure-level U/V wind with MetPy vorticity(); grid spacing comes from MetPy lat_lon_grid_deltas().",
    },
    "divergence": {
        "definition": "Horizontal divergence measures spreading or convergence of the wind field; positive values diverge and negative values converge.",
        "method": "Calculated from DWD pressure-level U/V wind with MetPy divergence(); grid spacing comes from MetPy lat_lon_grid_deltas().",
    },
}

SPECIAL_DIAGNOSTIC_SPECS = {
    "thetae_850": {
        "label": "850 hPa equivalent potential temperature", "unit": "K", "cmap": "turbo",
        "vmin": 275.0, "vmax": 355.0, "contours": [], "decimals": 1,
        "pressure_level_hpa": 850, "pressure_variable": "thetae",
        "definition": "Equivalent potential temperature combines temperature and moisture into the temperature an air parcel would reach after moist-adiabatic ascent and dry-adiabatic return to 1000 hPa.",
        "method": "850 hPa dew point is derived from DWD temperature and relative humidity with MetPy dewpoint_from_relative_humidity(); θe is then calculated with MetPy equivalent_potential_temperature().",
    },
    "frontogenesis_850": {
        "label": "850 hPa frontogenesis", "unit": "K/(100 km·3 h)", "cmap": "PuOr_r",
        "vmin": -12.0, "vmax": 12.0, "contours": [], "decimals": 2,
        "pressure_level_hpa": 850, "pressure_variable": "frontogenesis",
        "definition": "Frontogenesis measures how rapidly a horizontal potential-temperature gradient is strengthening or weakening.",
        "method": "Calculated from 850 hPa potential temperature and DWD U/V wind with MetPy frontogenesis(); converted to K per 100 km per 3 h.",
    },
    "absolute_vorticity_500": {
        "label": "500 hPa absolute vorticity", "unit": "1e-5 s^-1", "cmap": "viridis",
        "vmin": 0.0, "vmax": 30.0, "contours": [], "decimals": 1,
        "pressure_level_hpa": 500, "pressure_variable": "absolute_vorticity",
        "definition": "Absolute vorticity is the sum of the air flow's relative vorticity and planetary vorticity from Earth's rotation.",
        "method": "Calculated from DWD 500 hPa U/V wind and latitude with MetPy absolute_vorticity(); grid spacing comes from MetPy lat_lon_grid_deltas().",
    },
    "shear_850_500": {
        "label": "850–500 hPa wind shear", "unit": "m/s", "cmap": "plasma",
        "vmin": 0.0, "vmax": 45.0, "contours": [], "decimals": 1,
        "pressure_span_hpa": [850, 500], "diagnostic_group": "cross-level",
        "definition": "850–500 hPa bulk wind shear is the magnitude of the vector wind difference between the 500 hPa and 850 hPa pressure surfaces.",
        "method": "Calculated from direct DWD U/V wind components as NumPy hypot(U500−U850, V500−V850).",
    },
}

PRESSURE_LEVELS_HPA = (850, 700, 500)
PRESSURE_DISPLAY_SPECS = {
    "temp": {
        "label": "Pressure-level temperature", "unit": "degrees_celsius", "cmap": "coolwarm",
        "vmin": -45.0, "vmax": 25.0, "contours": list(np.arange(-60, 31, 5)),
        "line_color": "#6d1f1f", "decimals": 1, "label_every": 10,
    },
    "z": {
        "label": "Geopotential height", "unit": "dam", "cmap": "cividis",
        "vmin": 100.0, "vmax": 1000.0, "contours": [],
        "line_color": "#5d3a9b", "decimals": 1, "label_every": 12,
    },
    "rh": {
        "label": "Relative humidity", "unit": "%", "cmap": "YlGnBu",
        "vmin": 0.0, "vmax": 100.0, "contours": [20, 40, 60, 80, 90, 100],
        "line_color": "#166b8f", "decimals": 0, "label_every": 20,
    },
    "wind": {
        "label": "Wind speed", "unit": "m/s", "cmap": "plasma",
        "vmin": 0.0, "vmax": 50.0, "contours": [5, 10, 15, 20, 25, 30, 40, 50, 60],
        "line_color": "#9b4f00", "decimals": 1, "label_every": 10,
    },
    "theta": {
        "label": "Potential temperature", "unit": "K", "cmap": "magma",
        "vmin": 260.0, "vmax": 360.0, "contours": list(np.arange(250, 381, 5)),
        "line_color": "#7a3e00", "decimals": 1, "label_every": 10,
    },
    "vorticity": {
        "label": "Relative vorticity", "unit": "1e-5 s^-1", "cmap": "RdBu_r",
        "vmin": -20.0, "vmax": 20.0, "contours": [],
        "line_color": "#6a1b9a", "decimals": 1, "label_every": 10,
    },
    "divergence": {
        "label": "Horizontal divergence", "unit": "1e-5 s^-1", "cmap": "PuOr",
        "vmin": -20.0, "vmax": 20.0, "contours": [],
        "line_color": "#00695c", "decimals": 1, "label_every": 10,
    },
}


def pressure_spec(kind: str, level: int) -> dict:
    spec = dict(PRESSURE_DISPLAY_SPECS[kind])
    spec["label"] = f"{level} hPa {spec['label'].lower()}"
    if kind == "z":
        # Standard synoptic contour spacing: 3 dam lower troposphere, 6 dam at 500 hPa.
        step = 6 if level <= 500 else 3
        spec["contours"] = list(np.arange(0, 1201, step))
        # Level-specific display ranges improve colour contrast without affecting queried values.
        ranges = {850: (100.0, 180.0), 700: (250.0, 340.0), 500: (480.0, 600.0)}
        spec["vmin"], spec["vmax"] = ranges[level]
    elif kind == "temp":
        ranges = {850: (-35.0, 30.0), 700: (-45.0, 20.0), 500: (-60.0, 5.0)}
        spec["vmin"], spec["vmax"] = ranges[level]
    elif kind == "wind":
        ranges = {850: (0.0, 35.0), 700: (0.0, 45.0), 500: (0.0, 55.0)}
        spec["vmin"], spec["vmax"] = ranges[level]
    elif kind == "theta":
        ranges = {850: (270.0, 330.0), 700: (280.0, 345.0), 500: (300.0, 370.0)}
        spec["vmin"], spec["vmax"] = ranges[level]
    return spec


def list_field(cycle: str, key: str, cache: dict) -> list[dict]:
    spec = FIELD_SPECS[key]
    cache_key = (cycle, spec["directory"])
    if cache_key not in cache:
        url = f"{syn.BASE}/{cycle}/{spec['directory']}/"
        cache[cache_key] = syn.fetch_bytes(url, timeout=30).decode("utf-8", errors="replace")
    text = cache[cache_key]
    rows = []
    for filename, kind, run_text, lead_text, level, variable in FILE_RE.findall(text):
        if kind != spec["kind"] or variable != spec["variable"]:
            continue
        wanted_level = str(spec.get("level") or "")
        if (level or "") != wanted_level:
            continue
        run = datetime.strptime(run_text, "%Y%m%d%H").replace(tzinfo=timezone.utc)
        lead = int(lead_text)
        rows.append({
            "filename": filename,
            "run": run,
            "lead": lead,
            "valid": run + timedelta(hours=lead),
            "url": f"{syn.BASE}/{cycle}/{spec['directory']}/{filename}",
        })
    return rows


def discover_selection(now: datetime) -> tuple[datetime, int, dict[str, str]]:
    cache: dict[tuple[str, str], str] = {}
    candidates = []
    for cycle in syn.CYCLES:
        candidates.extend((cycle, row) for row in list_field(cycle, "t_2m", cache))
    if not candidates:
        raise RuntimeError("No ICON-EU T_2M products advertised by DWD")
    candidates.sort(key=lambda item: (
        abs((item[1]["valid"] - now).total_seconds()),
        -item[1]["run"].timestamp(),
        item[1]["lead"],
    ))

    for cycle, selected in candidates:
        run, lead = selected["run"], selected["lead"]
        urls = {"t_2m": selected["url"]}
        complete = True
        for key in FIELD_SPECS:
            if key == "t_2m":
                continue
            rows = list_field(cycle, key, cache)
            match = next((row for row in rows if row["run"] == run and row["lead"] == lead), None)
            if not match:
                complete = False
                break
            urls[key] = match["url"]
        if complete:
            return run, lead, urls
    raise RuntimeError("Could not find a complete ICON-EU interactive field set")


def discover_time_series(now: datetime, radius: int = 1) -> tuple[datetime, list[tuple[int, dict[str, str]]], int]:
    """Return a bounded set of complete leads from one run around current time."""
    run, selected_lead, _ = discover_selection(now)
    cycle = f"{run.hour:02d}"
    cache: dict[tuple[str, str], str] = {}
    rows_by_field = {key: list_field(cycle, key, cache) for key in FIELD_SPECS}
    leads_by_field = {
        key: {row["lead"]: row for row in rows if row["run"] == run}
        for key, rows in rows_by_field.items()
    }
    common = sorted(set.intersection(*(set(rows) for rows in leads_by_field.values())))
    if not common:
        raise RuntimeError(f"No complete ICON-EU leads for run {run.isoformat()}")
    valid_times = [run + timedelta(hours=lead) for lead in common]
    past_indices = [index for index, valid in enumerate(valid_times) if valid <= now]
    current_full_index = past_indices[-1] if past_indices else 0
    start = max(0, current_full_index - radius)
    stop = min(len(common), current_full_index + radius + 1)
    # Preserve the requested window width near the edges.
    width = min(len(common), radius * 2 + 1)
    if stop - start < width:
        if start == 0:
            stop = min(len(common), width)
        else:
            start = max(0, len(common) - width)
    selected = []
    for lead in common[start:stop]:
        urls = {key: leads_by_field[key][lead]["url"] for key in FIELD_SPECS}
        selected.append((lead, urls))
    current_index = next(
        (index for index, (lead, _) in enumerate(selected) if lead == common[current_full_index]),
        min(range(len(selected)), key=lambda index: abs(selected[index][0] - selected_lead)),
    )
    return run, selected, current_index


def regular_grid(data: xr.DataArray) -> xr.DataArray:
    data = syn.normalize_grid(data)
    lat_name = "latitude" if "latitude" in data.coords else "lat"
    lon_name = "longitude" if "longitude" in data.coords else "lon"
    if float(data[lat_name][0]) < float(data[lat_name][-1]):
        data = data.sortby(lat_name, ascending=False)
    if float(data[lon_name][0]) > float(data[lon_name][-1]):
        data = data.sortby(lon_name)
    return data
def regular_grids(raw: dict[str, xr.DataArray]) -> dict[str, xr.DataArray]:
    return {key: regular_grid(value) for key, value in raw.items()}


def prepared_fields_from_grids(
    grids: dict[str, xr.DataArray],
) -> tuple[
    dict[str, np.ndarray[tuple[int, int], np.dtype[np.float32]]],
    np.ndarray[tuple[int], np.dtype[np.float64]],
    np.ndarray[tuple[int], np.dtype[np.float64]],
]:
    base = grids["t_2m"]
    lat_name = "latitude" if "latitude" in base.coords else "lat"
    lon_name = "longitude" if "longitude" in base.coords else "lon"
    lats = np.asarray(base[lat_name].values, dtype=np.float64)
    lons = np.asarray(base[lon_name].values, dtype=np.float64)
    if (
        lats.ndim != 1 or lons.ndim != 1 or not lats.size or not lons.size or
        not np.all(np.isfinite(lats)) or not np.all(np.isfinite(lons)) or
        np.any((lats < -90) | (lats > 90)) or np.any((lons < -180) | (lons > 180))
    ):
        raise RuntimeError("ICON-EU grid coordinates are invalid")
    for name, axis in (("latitude", lats), ("longitude", lons)):
        differences = np.diff(axis)
        if differences.size and not (np.all(differences > 0) or np.all(differences < 0)):
            raise RuntimeError(f"ICON-EU {name} coordinates are not strictly monotonic")
    for name, grid in grids.items():
        if not ({"latitude", "lat"} & set(grid.coords)) or not ({"longitude", "lon"} & set(grid.coords)):
            raise RuntimeError(f"Grid coordinates are missing for {name}")
        grid_lat = "latitude" if "latitude" in grid.coords else "lat"
        grid_lon = "longitude" if "longitude" in grid.coords else "lon"
        grid_lats = np.asarray(grid[grid_lat].values, dtype=np.float64)
        grid_lons = np.asarray(grid[grid_lon].values, dtype=np.float64)
        values = np.asarray(grid.values, dtype=np.float32)
        if not np.array_equal(grid_lats, lats) or not np.array_equal(grid_lons, lons):
            raise RuntimeError(f"Grid coordinates do not match t_2m for {name}")
        if values.shape != (len(lats), len(lons)):
            raise RuntimeError(f"Grid shape is invalid for {name}: {values.shape}")
        if np.isinf(values).any():
            raise RuntimeError(f"Grid contains infinite values for {name}")

    temperature_k = np.asarray(grids["t_2m"].values, dtype=np.float32)
    rh2m = np.asarray(grids["relhum_2m"].values, dtype=np.float32)
    arrays = {
        "t2m": temperature_k - 273.15,
        "pmsl": np.asarray(grids["pmsl"].values, dtype=np.float32) / 100.0,
        "rh2m": rh2m,
        "cloud": np.asarray(grids["clct"].values, dtype=np.float32),
        "precip": np.asarray(grids["tot_prec"].values, dtype=np.float32),
    }
    arrays["dewpoint2m"] = np.asarray(
        mpcalc.dewpoint_from_relative_humidity(
            temperature_k * units.kelvin,
            rh2m * units.percent,
        ).to("degC").magnitude,
        dtype=np.float32,
    )

    dx, dy = mpcalc.lat_lon_grid_deltas(lons * units.degree, lats * units.degree)
    for level in PRESSURE_LEVELS_HPA:
        temp_k = np.asarray(grids[f"t_{level}"].values, dtype=np.float32)
        arrays[f"temp_{level}"] = temp_k - 273.15
        arrays[f"z_{level}"] = np.asarray(grids[f"fi_{level}"].values, dtype=np.float32) / 9.80665 / 10.0
        arrays[f"rh_{level}"] = np.asarray(grids[f"rh_{level}"].values, dtype=np.float32)
        pu = np.asarray(grids[f"u_{level}"].values, dtype=np.float32)
        pv = np.asarray(grids[f"v_{level}"].values, dtype=np.float32)
        arrays[f"wind_{level}"] = np.hypot(pu, pv).astype(np.float32)
        arrays[f"theta_{level}"] = np.asarray(
            mpcalc.potential_temperature(level * units.hPa, temp_k * units.kelvin).magnitude,
            dtype=np.float32,
        )
        arrays[f"vorticity_{level}"] = np.asarray(
            mpcalc.vorticity(
                pu * units("m/s"), pv * units("m/s"), dx=dx, dy=dy,
            ).to("1/s").magnitude * 1e5,
            dtype=np.float32,
        )
        arrays[f"divergence_{level}"] = np.asarray(
            mpcalc.divergence(
                pu * units("m/s"), pv * units("m/s"), dx=dx, dy=dy,
            ).to("1/s").magnitude * 1e5,
            dtype=np.float32,
        )
        arrays[f"_u_{level}"] = pu
        arrays[f"_v_{level}"] = pv

    t850_k = np.asarray(grids["t_850"].values, dtype=np.float32)
    rh850 = np.asarray(grids["rh_850"].values, dtype=np.float32)
    dewpoint850 = mpcalc.dewpoint_from_relative_humidity(
        t850_k * units.kelvin, rh850 * units.percent,
    ).to("kelvin")
    arrays["thetae_850"] = np.asarray(
        mpcalc.equivalent_potential_temperature(
            850 * units.hPa, t850_k * units.kelvin, dewpoint850,
        ).to("kelvin").magnitude,
        dtype=np.float32,
    )
    fronto_si = mpcalc.frontogenesis(
        arrays["theta_850"] * units.kelvin,
        arrays["_u_850"] * units("m/s"),
        arrays["_v_850"] * units("m/s"),
        dx=dx, dy=dy,
    ).to("kelvin / meter / second").magnitude
    arrays["frontogenesis_850"] = np.asarray(fronto_si * (100_000.0 * 10_800.0), dtype=np.float32)
    arrays["absolute_vorticity_500"] = np.asarray(
        mpcalc.absolute_vorticity(
            arrays["_u_500"] * units("m/s"),
            arrays["_v_500"] * units("m/s"),
            dx=dx, dy=dy,
            latitude=lats[:, None] * units.degree,
        ).to("1/s").magnitude * 1e5,
        dtype=np.float32,
    )
    arrays["shear_850_500"] = np.hypot(
        arrays["_u_500"] - arrays["_u_850"],
        arrays["_v_500"] - arrays["_v_850"],
    ).astype(np.float32)

    u = np.asarray(grids["u_10m"].values, dtype=np.float32)
    v = np.asarray(grids["v_10m"].values, dtype=np.float32)
    arrays["wind"] = np.hypot(u, v).astype(np.float32)
    arrays["_u10"] = u
    arrays["_v10"] = v

    shape = arrays["t2m"].shape
    for key, array in arrays.items():
        if array.shape != shape:
            raise RuntimeError(f"Grid mismatch for {key}: {array.shape} != {shape}")
    return arrays, lats, lons


def prepared_fields(
    raw: dict[str, xr.DataArray],
) -> tuple[
    dict[str, np.ndarray[tuple[int, int], np.dtype[np.float32]]],
    np.ndarray[tuple[int], np.dtype[np.float64]],
    np.ndarray[tuple[int], np.dtype[np.float64]],
]:
    return prepared_fields_from_grids(regular_grids(raw))


def rgb_hex(rgb: tuple[float, float, float, float]) -> str:
    values = np.clip(np.asarray(rgb[:3]) * 255.0, 0, 255).astype(int)
    return "#" + "".join(f"{value:02x}" for value in values)


def color_stops(spec: dict, count: int = 7) -> list[dict]:
    cmap = matplotlib.colormaps[spec["cmap"]]
    values = np.linspace(spec["vmin"], spec["vmax"], count)
    return [
        {"value": float(value), "color": rgb_hex(cmap(i / (count - 1)))}
        for i, value in enumerate(values)
    ]


def render_fill(
    array: np.ndarray[tuple[int, int], np.dtype[np.float32]],
    spec: dict,
    output: Path,
) -> None:
    finite = np.isfinite(array)
    normalized = np.clip((array - spec["vmin"]) / (spec["vmax"] - spec["vmin"]), 0.0, 1.0)
    rgba = (matplotlib.colormaps[spec["cmap"]](normalized) * 255.0).astype(np.uint8)
    rgba[..., 3] = np.where(finite, 255, 0).astype(np.uint8)
    image = Image.fromarray(rgba, mode="RGBA")
    image = image.resize(
        (image.width * 2, image.height * 2),
        resample=Image.Resampling.BILINEAR,
    )
    image.save(output, "WEBP", quality=88, method=6)


def contour_geojson(
    lons: np.ndarray[tuple[int], np.dtype[np.float64]],
    lats: np.ndarray[tuple[int], np.dtype[np.float64]],
    array: np.ndarray[tuple[int, int], np.dtype[np.float32]],
    spec: dict,
    output: Path,
) -> None:
    finite = array[np.isfinite(array)]
    if finite.size == 0:
        output.write_text('{"type":"FeatureCollection","features":[]}\n', encoding="utf-8")
        return
    lo, hi = float(np.nanmin(finite)), float(np.nanmax(finite))
    levels = [float(level) for level in spec["contours"] if lo <= float(level) <= hi]
    features = []
    if levels:
        fig, ax = plt.subplots(figsize=(2, 2), dpi=50)
        contour = ax.contour(lons, lats, array, levels=levels)
        for level, segments in zip(contour.levels, contour.allsegs):
            ranked = sorted((segment for segment in segments if len(segment) >= 2), key=len, reverse=True)
            for index, segment in enumerate(ranked):
                step = max(1, len(segment) // 1200)
                sampled = segment[::step]
                if not np.array_equal(sampled[-1], segment[-1]):
                    sampled = np.vstack([sampled, segment[-1]])
                coords = [[round(float(x), 5), round(float(y), 5)] for x, y in sampled]
                features.append({
                    "type": "Feature",
                    "properties": {
                        "level": float(level),
                        "label": bool(index == 0 and (
                            not spec.get("label_every")
                            or abs(level / spec["label_every"] - round(level / spec["label_every"])) < 1e-6
                        )),
                        "text": f"{level:.{spec['decimals']}f} {spec['unit']}",
                    },
                    "geometry": {"type": "LineString", "coordinates": coords},
                })
        plt.close(fig)
    payload = {"type": "FeatureCollection", "features": features}
    output.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8")


def write_grid(
    array: np.ndarray[tuple[int, int], np.dtype[np.float32]],
    output: Path,
) -> None:
    contiguous = np.ascontiguousarray(array.astype("<f4", copy=False))
    with gzip.open(output, "wb", compresslevel=6) as handle:
        handle.write(contiguous.tobytes(order="C"))
def wind_vectors_geojson(
    lons: np.ndarray[tuple[int], np.dtype[np.float64]],
    lats: np.ndarray[tuple[int], np.dtype[np.float64]],
    u: np.ndarray[tuple[int, int], np.dtype[np.float32]],
    v: np.ndarray[tuple[int, int], np.dtype[np.float32]],
    output: Path,
    spacing_degrees: float = 2.0,
) -> None:
    lon_step = abs(float(np.median(np.diff(lons))))
    lat_step = abs(float(np.median(np.diff(lats))))
    xs = max(1, round(spacing_degrees / lon_step))
    ys = max(1, round(spacing_degrees / lat_step))
    features = []
    for iy in range(0, len(lats), ys):
        for ix in range(0, len(lons), xs):
            uu, vv = float(u[iy, ix]), float(v[iy, ix])
            if not math.isfinite(uu) or not math.isfinite(vv):
                continue
            speed = math.hypot(uu, vv)
            to_degrees = (math.degrees(math.atan2(uu, vv)) + 360.0) % 360.0
            features.append({
                "type": "Feature",
                "properties": {
                    "u": round(uu, 2), "v": round(vv, 2),
                    "speed": round(speed, 2), "to_degrees": round(to_degrees, 1),
                },
                "geometry": {
                    "type": "Point",
                    "coordinates": [round(float(lons[ix]), 5), round(float(lats[iy]), 5)],
                },
            })
    output.write_text(
        json.dumps({"type": "FeatureCollection", "features": features}, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
def interactive_metadata(
    arrays: dict[str, np.ndarray[tuple[int, int], np.dtype[np.float32]]],
    lats: np.ndarray[tuple[int], np.dtype[np.float64]],
    lons: np.ndarray[tuple[int], np.dtype[np.float64]],
    output_dir: Path,
    run: datetime,
    lead: int,
    public_prefix: str = "model",
) -> dict:
    south, north = float(np.min(lats)), float(np.max(lats))
    west, east = float(np.min(lons)), float(np.max(lons))
    fields = {}
    layers = []
    lon_spacing = abs(float(np.median(np.diff(lons))))
    lat_spacing = abs(float(np.median(np.diff(lats))))
    raster_bounds = [
        [south - lat_spacing / 2.0, west - lon_spacing / 2.0],
        [north + lat_spacing / 2.0, east + lon_spacing / 2.0],
    ]

    defaults = {
        "t2m": {"fill": True, "contours": True},
        "pmsl": {"fill": False, "contours": True},
        "wind": {"fill": False, "contours": False},
    }
    for field_id, spec in DISPLAY_SPECS.items():
        array = arrays[field_id]
        fill_file = f"{field_id}-fill.webp"
        contour_file = f"{field_id}-contours.geojson"
        grid_file = f"{field_id}.f32.gz"
        render_fill(array, spec, output_dir / fill_file)
        write_grid(array, output_dir / grid_file)

        fields[field_id] = {
            "label": spec["label"],
            "unit": spec["unit"],
            "decimals": spec["decimals"],
            **PARAMETER_INFO[field_id],
            "grid_file": f"{public_prefix}/{grid_file}",
            "fill_file": f"{public_prefix}/{fill_file}",
            "range": [spec["vmin"], spec["vmax"]],
            "color_stops": color_stops(spec),
            "shape": [int(array.shape[0]), int(array.shape[1])],
            "lat_start": float(lats[0]), "lat_step": float(np.median(np.diff(lats))),
            "lon_start": float(lons[0]), "lon_step": float(np.median(np.diff(lons))),
        }
        enabled = defaults.get(field_id, {})
        layers.append({
            "id": f"{field_id}_fill", "field": field_id, "kind": "raster",
            "label": f"{spec['label']} · colour", "group": "ICON-EU fields",
            "file": f"{public_prefix}/{fill_file}", "bounds": raster_bounds,
            "default": bool(enabled.get("fill")), "opacity": 0.55,
            "display_resampling": "bilinear_2x",
        })
        if spec["contours"]:
            contour_geojson(lons, lats, array, spec, output_dir / contour_file)
            fields[field_id]["contour_file"] = f"{public_prefix}/{contour_file}"
            layers.append({
                "id": f"{field_id}_contours", "field": field_id, "kind": "contours",
                "label": f"{spec['label']} · isolines", "group": "ICON-EU fields",
                "file": f"{public_prefix}/{contour_file}", "line_color": spec["line_color"],
                "default": bool(enabled.get("contours")), "opacity": 0.9,
            })

    pressure_fields = {}
    for level in PRESSURE_LEVELS_HPA:
        pressure_fields[str(level)] = {}
        for kind in ("temp", "z", "rh", "wind", "theta", "vorticity", "divergence"):
            field_id = f"{kind}_{level}"
            array = arrays[field_id]
            spec = pressure_spec(kind, level)
            fill_file = f"{field_id}-fill.webp"
            contour_file = f"{field_id}-contours.geojson"
            grid_file = f"{field_id}.f32.gz"
            render_fill(array, spec, output_dir / fill_file)
            write_grid(array, output_dir / grid_file)
            field_meta = {
                "label": spec["label"], "unit": spec["unit"], "decimals": spec["decimals"],
                **PRESSURE_PARAMETER_INFO[kind],
                "pressure_level_hpa": level, "pressure_variable": kind,
                "grid_file": f"{public_prefix}/{grid_file}",
                "fill_file": f"{public_prefix}/{fill_file}",
                "range": [spec["vmin"], spec["vmax"]],
                "color_stops": color_stops(spec),
                "shape": [int(array.shape[0]), int(array.shape[1])],
                "lat_start": float(lats[0]), "lat_step": float(np.median(np.diff(lats))),
                "lon_start": float(lons[0]), "lon_step": float(np.median(np.diff(lons))),
            }
            fields[field_id] = field_meta
            pressure_fields[str(level)][kind] = field_id
            layers.append({
                "id": f"pressure_{kind}_fill_{level}", "field": field_id, "kind": "raster",
                "label": f"{spec['label']} · colour", "group": "Pressure-level fields",
                "file": f"{public_prefix}/{fill_file}", "bounds": raster_bounds,
                "pressure_level_hpa": level, "pressure_variable": kind,
                "default": False, "opacity": 0.55, "display_resampling": "bilinear_2x",
            })
            if spec["contours"]:
                contour_geojson(lons, lats, array, spec, output_dir / contour_file)
                field_meta["contour_file"] = f"{public_prefix}/{contour_file}"
                layers.append({
                    "id": f"pressure_{kind}_contours_{level}", "field": field_id, "kind": "contours",
                    "label": f"{spec['label']} · isolines", "group": "Pressure-level fields",
                    "file": f"{public_prefix}/{contour_file}", "line_color": spec["line_color"],
                    "pressure_level_hpa": level, "pressure_variable": kind,
                    "default": False, "opacity": 0.9,
                })

        pressure_vectors_file = f"wind-{level}-vectors.geojson"
        wind_vectors_geojson(
            lons, lats, arrays[f"_u_{level}"], arrays[f"_v_{level}"],
            output_dir / pressure_vectors_file, spacing_degrees=2.0,
        )
        layers.append({
            "id": f"pressure_wind_vectors_{level}", "field": f"wind_{level}", "kind": "vectors",
            "label": f"{level} hPa wind · vectors", "group": "Pressure-level fields",
            "file": f"{public_prefix}/{pressure_vectors_file}",
            "pressure_level_hpa": level, "pressure_variable": "wind",
            "default": False, "opacity": 0.85,
        })

    for field_id, spec in SPECIAL_DIAGNOSTIC_SPECS.items():
        array = arrays[field_id]
        fill_file = f"{field_id}-fill.webp"
        grid_file = f"{field_id}.f32.gz"
        render_fill(array, spec, output_dir / fill_file)
        write_grid(array, output_dir / grid_file)
        field_meta = {
            "label": spec["label"], "unit": spec["unit"], "decimals": spec["decimals"],
            "definition": spec["definition"], "method": spec["method"],
            "grid_file": f"{public_prefix}/{grid_file}",
            "fill_file": f"{public_prefix}/{fill_file}",
            "range": [spec["vmin"], spec["vmax"]],
            "color_stops": color_stops(spec),
            "shape": [int(array.shape[0]), int(array.shape[1])],
            "lat_start": float(lats[0]), "lat_step": float(np.median(np.diff(lats))),
            "lon_start": float(lons[0]), "lon_step": float(np.median(np.diff(lons))),
        }
        for key in ("pressure_level_hpa", "pressure_variable", "pressure_span_hpa", "diagnostic_group"):
            if key in spec:
                field_meta[key] = spec[key]
        fields[field_id] = field_meta
        layer = {
            "id": f"diagnostic_{field_id}_fill", "field": field_id, "kind": "raster",
            "label": f"{spec['label']} · colour", "group": "MetPy diagnostics",
            "file": f"{public_prefix}/{fill_file}", "bounds": raster_bounds,
            "default": False, "opacity": 0.58, "display_resampling": "bilinear_2x",
        }
        for key in ("pressure_level_hpa", "pressure_variable", "pressure_span_hpa", "diagnostic_group"):
            if key in spec:
                layer[key] = spec[key]
        layers.append(layer)

    sat_west, sat_south, sat_east, sat_north = syn.BBOX
    satellite_bounds = [[sat_south, sat_west], [sat_north, sat_east]]
    layers[0:0] = [
        {
            "id": "satellite_geocolour", "kind": "satellite",
            "label": "Meteosat FCI · Natural colour", "group": "Satellite",
            "file": "satellite/geocolour-raw.webp", "bounds": satellite_bounds,
            "default": True, "opacity": 0.65,
        },
        {
            "id": "satellite_ir105", "kind": "satellite",
            "label": "Meteosat FCI · Infrared 10.5 µm", "group": "Satellite",
            "file": "satellite/ir105-raw.webp", "bounds": satellite_bounds,
            "default": False, "opacity": 0.65,
        },
    ]

    return {
        "version": 1,
        "run_at": run.isoformat().replace("+00:00", "Z"),
        "forecast_hour": lead,
        "valid_at": (run + timedelta(hours=lead)).isoformat().replace("+00:00", "Z"),
        "bounds": satellite_bounds,
        "native_grid": {
            "shape": [int(len(lats)), int(len(lons))],
            "spacing_degrees": float(abs(np.median(np.diff(lons)))),
        },
        "sampling_modes": ["bilinear", "nearest"],
        "pressure_levels_hpa": list(PRESSURE_LEVELS_HPA),
        "default_pressure_level_hpa": 500,
        "pressure_fields": pressure_fields,
        "fields": fields,
        "layers": layers,
        "notes": {
            "precip": "TOT_PREC is accumulated precipitation from model initialization to valid time.",
            "fills": "Colour rasters are bilinear-resampled 2x display products; queried values come from the native numerical Float32 grids.",
        },
    }
@app.command()
def main(
    output: Annotated[Path, typer.Option()] = Path("model/output"),
    background: Annotated[Path, typer.Option()] = Path("satellite/output/geocolour.webp"),
    satellite_meta: Annotated[Path, typer.Option()] = Path("satellite/output/latest.json"),
    time_radius: Annotated[
        str,
        typer.Option(metavar="INTEGER", help="Forecast steps before/after nearest current valid time"),
    ] = "1",
    skip_zarr: Annotated[bool, typer.Option(help="Skip the local Zarr v3 cube prototype")] = False,
) -> None:
    try:
        time_radius_value = int(time_radius)
    except ValueError:
        typer.echo(f"invalid int value: {time_radius!r}", err=True)
        raise typer.Exit(code=2) from None
    if time_radius_value < 0 or time_radius_value > 4:
        typer.echo("--time-radius must be between 0 and 4", err=True)
        raise typer.Exit(code=1)
    now = datetime.now(timezone.utc)
    run, selections, current_index = discover_time_series(now, radius=time_radius_value)
    output_dir = output
    output_dir.mkdir(parents=True, exist_ok=True)
    if not background.exists():
        raise RuntimeError(f"Satellite background missing: {background}")

    satellite_observed_at = None
    satellite_generated_at = None
    satellite_metadata = {}
    satellite_meta_path = satellite_meta
    if satellite_meta_path.exists():
        satellite_metadata = json.loads(satellite_meta_path.read_text(encoding="utf-8"))
        satellite_observed_at = (
            satellite_metadata.get("products", {}).get("geocolour", {}) or {}
        ).get("observed_at")
        satellite_generated_at = satellite_metadata.get("generated_at")

    satellite_backend = satellite_metadata.get("backend") or "eumetview-wms"
    satellite_native = satellite_backend == "satpy-native-fci-l1c"
    satellite_source = {
        "backend": satellite_backend,
        "kind": "native-derived" if satellite_native else "rendered-image",
        "label": "EUMETSAT FCI Level-1c → Satpy" if satellite_native else "EUMETView WMS image",
        "queryable_ir": "sat_ir105_bt" in (satellite_metadata.get("numeric_fields") or {}),
    }
    geocolour_product = (satellite_metadata.get("products", {}).get("geocolour", {}) or {})

    time_steps = []
    current_raw = None
    current_urls = None
    current_lead = selections[current_index][0]
    cube_writer = None
    cube_manifest = None
    with tempfile.TemporaryDirectory(prefix="read-sensor-icon-") as temporary:
        workdir = Path(temporary)
        for index, (lead, urls) in enumerate(selections):
            raw = {name: syn.open_grib(url, workdir) for name, url in urls.items()}
            grids = regular_grids(raw)
            arrays, lats, lons = prepared_fields_from_grids(grids)
            if not skip_zarr:
                if cube_writer is None:
                    cube_writer = IconZarrCubeWriter(
                        output_dir / "cube.zarr",
                        run=run,
                        leads=[item[0] for item in selections],
                        levels=PRESSURE_LEVELS_HPA,
                        lats=lats,
                        lons=lons,
                    )
                cube_writer.write_time(index, grids)
            step_key = f"f{lead:03d}"
            step_dir = output_dir / "times" / step_key
            step_dir.mkdir(parents=True, exist_ok=True)
            step_meta = interactive_metadata(
                arrays, lats, lons, step_dir, run, lead,
                public_prefix=f"model/times/{step_key}",
            )
            step_meta["satellite_observed_at"] = satellite_observed_at
            step_meta["satellite_source"] = dict(satellite_source)
            for layer in step_meta["layers"]:
                if layer.get("id") == "satellite_geocolour":
                    layer["label"] = "Meteosat FCI · Natural colour"
                    layer["source_kind"] = geocolour_product.get("source_kind") or satellite_source["kind"]
                    layer["source_label"] = geocolour_product.get("source_label") or satellite_source["label"]
                    layer["daylight_only"] = bool(geocolour_product.get("daylight_only"))
                    layer["daylight_coverage_fraction"] = geocolour_product.get("daylight_coverage_fraction")
                    layer["definition"] = geocolour_product.get("definition") or "A multispectral RGB composite designed to resemble the visible appearance of clouds and the surface."
                    layer["method"] = geocolour_product.get("method") or (
                        "Native EUMETSAT FCI Level-1c NetCDF → Satpy fci_l1c_nc → natural_color composite → nearest-neighbour Europe resampling → WebP."
                        if satellite_native
                        else "Rendered EUMETView WMS image downloaded for display; no underlying numerical grid is available from this fallback."
                    )
                elif layer.get("id") == "satellite_ir105":
                    layer["label"] = "Meteosat FCI · Infrared 10.5 µm"
                    layer["source_kind"] = satellite_source["kind"]
                    layer["source_label"] = satellite_source["label"]
                    layer["definition"] = "Thermal infrared radiation near 10.5 µm; colder brightness temperatures usually indicate higher cloud tops, while warmer values often represent lower cloud or surface."
                    layer["method"] = (
                        "Native EUMETSAT FCI Level-1c NetCDF → Satpy fci_l1c_nc → ir_105 calibrated dataset → nearest-neighbour Europe resampling; display image and numerical brightness-temperature grid are generated separately."
                        if satellite_native
                        else "Rendered EUMETView WMS infrared image downloaded for display; numerical brightness temperature is not available from this fallback."
                    )
            existing_satellite_ids = {layer.get("id") for layer in step_meta["layers"]}
            for product_key, product in (satellite_metadata.get("products") or {}).items():
                if product_key in {"geocolour", "ir105"}:
                    continue
                raw_file = product.get("raw_file")
                if not raw_file:
                    continue
                layer_id = f"satellite_{product_key}"
                if layer_id in existing_satellite_ids:
                    continue
                step_meta["layers"].insert(2, {
                    "id": layer_id,
                    "kind": "satellite",
                    "label": product.get("title") or product_key.replace("_", " ").title(),
                    "group": "Satellite",
                    "file": f"satellite/{raw_file}",
                    "bounds": step_meta["bounds"],
                    "default": False,
                    "opacity": 0.68,
                    "source_kind": product.get("source_kind") or satellite_source["kind"],
                    "source_label": satellite_source["label"],
                    "daylight_only": bool(product.get("daylight_only")),
                    "daylight_coverage_fraction": product.get("daylight_coverage_fraction"),
                    "definition": product.get("definition") or product.get("subtitle") or "Derived satellite composite.",
                    "method": product.get("method") or "Native EUMETSAT FCI Level-1c processed with Satpy.",
                })

            for field_id, field_meta in (satellite_metadata.get("numeric_fields") or {}).items():
                step_meta["fields"][field_id] = dict(field_meta)
                if field_id == "sat_ir105_bt":
                    step_meta["fields"][field_id]["label"] = "FCI 10.5 µm brightness temperature"
                    for layer in step_meta["layers"]:
                        if layer.get("id") == "satellite_ir105":
                            layer["field"] = field_id
                            layer["query_label"] = "Brightness temperature"
                            break
            step_meta["dimensions"] = {
                "time": {"forecast_hour": lead, "valid_at": step_meta["valid_at"]},
                "horizontal": {"coordinates": ["latitude", "longitude"]},
                "pressure_level_hpa": {
                    "values": list(PRESSURE_LEVELS_HPA),
                    "variables": ["temperature", "geopotential_height", "relative_humidity", "wind", "potential_temperature", "relative_vorticity", "horizontal_divergence", "equivalent_potential_temperature_850", "frontogenesis_850", "absolute_vorticity_500", "wind_shear_850_500"],
                },
            }
            meta_file = step_dir / "meta.json"
            meta_file.write_text(json.dumps(step_meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            time_steps.append({
                "forecast_hour": lead,
                "valid_at": step_meta["valid_at"],
                "meta_file": f"model/times/{step_key}/meta.json",
            })
            if index == current_index:
                current_raw = raw
                current_urls = urls
                current_meta = step_meta

        if current_raw is None or current_urls is None:
            raise RuntimeError("Current multidimensional time step was not generated")
        static_meta = syn.render(
            current_raw["t_2m"], current_raw["pmsl"], current_raw["u_10m"], current_raw["v_10m"],
            background, output_dir / "synoptic.webp", run, current_lead,
        )

    if cube_writer is not None:
        cube_writer.write_manifest(output_dir / "cube-manifest.json")
        cube_manifest = cube_writer.manifest()

    timeline = {
        "version": 1,
        "run_at": run.isoformat().replace("+00:00", "Z"),
        "current_index": current_index,
        "steps": time_steps,
        "dimensions": {
            "time": len(time_steps),
            "surface_field": len(DISPLAY_SPECS),
            "pressure_level": len(PRESSURE_LEVELS_HPA),
            "pressure_variable": len(PRESSURE_DISPLAY_SPECS),
            "latitude": int(current_meta["native_grid"]["shape"][0]),
            "longitude": int(current_meta["native_grid"]["shape"][1]),
        },
        "policy": "previous / latest-valid-not-after-now / next complete valid time from one ICON-EU run",
    }
    (output_dir / "timeline.json").write_text(
        json.dumps(timeline, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    current_meta["timeline_file"] = "model/timeline.json"
    current_meta["timeline"] = timeline
    static_meta["interactive"] = current_meta
    static_meta["generated_at"] = now.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    static_meta["satellite_observed_at"] = satellite_observed_at
    static_meta["satellite_generated_at"] = satellite_generated_at
    static_meta["files"] = current_urls
    static_meta["cube"] = cube_manifest
    (output_dir / "latest.json").write_text(
        json.dumps(static_meta, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "run_at": static_meta["run_at"],
        "forecast_hour": current_lead,
        "valid_at": static_meta["valid_at"],
        "timeline_steps": [step["forecast_hour"] for step in time_steps],
        "interactive_fields": sorted(static_meta["interactive"]["fields"]),
        "interactive_layers": len(static_meta["interactive"]["layers"]),
        "zarr_cube": cube_manifest,
    }, indent=2))


if __name__ == "__main__":
    app()
