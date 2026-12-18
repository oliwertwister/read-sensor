#!/usr/bin/env python3
"""Refresh the worldwide operational WMO SYNOP station catalog from OSCAR/Surface."""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, TypeGuard
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import typer

app = typer.Typer(rich_markup_mode=None)

OSCAR_SEARCH_URL = "https://oscar.wmo.int/surface/rest/api/search/station"
USER_AGENT = "read-sensor/1.3 SYNOP dashboard"
WMO_WIGOS_RE = re.compile(r"^0-20000-0-(\d{5})$")


def is_finite_number(value: object) -> TypeGuard[int | float]:
    return (
        not isinstance(value, bool)
        and (isinstance(value, int) or isinstance(value, float) and math.isfinite(value))
    )


def iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def fetch_json(url: str, timeout: int = 90) -> dict:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def wmo_index(station: dict) -> str | None:
    if not isinstance(station, dict):
        return None
    identifiers = station.get("wigosStationIdentifiers") or []
    if not isinstance(identifiers, list):
        return None
    for require_primary in (True, False):
        for item in identifiers:
            if not isinstance(item, dict):
                continue
            if require_primary and not item.get("primary"):
                continue
            match = WMO_WIGOS_RE.fullmatch(str(item.get("wigosStationIdentifier") or ""))
            if match:
                return match.group(1)
    return None


def parse_oscar_stations(payload: dict) -> list[dict]:
    if not isinstance(payload, dict) or not isinstance(payload.get("stationSearchResults"), list):
        raise ValueError("OSCAR response has no station result list")
    by_wmo: dict[str, dict] = {}
    for item in payload["stationSearchResults"]:
        if not isinstance(item, dict):
            continue
        if str(item.get("declaredStatus") or "").casefold() != "operational":
            continue
        wmo = wmo_index(item)
        if not wmo:
            continue
        lat = item.get("latitude")
        lon = item.get("longitude")
        if (
            not is_finite_number(lat) or not is_finite_number(lon)
            or not -90 <= lat <= 90 or not -180 <= lon <= 180
        ):
            continue
        name_value = item.get("name")
        name = name_value.strip() if isinstance(name_value, str) else ""
        elevation = item.get("elevation")
        station = {
            "wmo": wmo,
            "name": name or wmo,
            "territory": item.get("territory") if isinstance(item.get("territory"), str) else None,
            "region": item.get("region") if isinstance(item.get("region"), str) else None,
            "lat": round(float(lat), 6),
            "lon": round(float(lon), 6),
            "elev_m": elevation
            if is_finite_number(elevation) and -500 <= elevation <= 9000
            else None,
        }
        existing = by_wmo.get(wmo)
        if existing is None or len(station["name"]) > len(existing["name"]):
            by_wmo[wmo] = station
    return sorted(by_wmo.values(), key=lambda station: (station["territory"] or "", station["name"].casefold(), station["wmo"]))


def fetch_world_catalog() -> list[dict]:
    query = urlencode({
        "facilityType": "landFixed,seaFixed",
        "items": "50000",
        "page": "1",
    })
    payload = fetch_json(f"{OSCAR_SEARCH_URL}?{query}")
    page_count = payload.get("pageCount", 1)
    if isinstance(page_count, bool) or not isinstance(page_count, int) or page_count != 1:
        raise RuntimeError("OSCAR station result unexpectedly requires pagination")
    return parse_oscar_stations(payload)


def build_payload(now: datetime, stations: list[dict]) -> dict:
    territories = sorted({station["territory"] for station in stations if station.get("territory")})
    return {
        "generated_at": iso_utc(now),
        "source": "WMO OSCAR/Surface",
        "source_url": OSCAR_SEARCH_URL,
        "station_count": len(stations),
        "territory_count": len(territories),
        "stations": stations,
    }


@app.command()
def main(output: Annotated[Path, typer.Option()] = Path("synop/stations.json")) -> None:
    stations = fetch_world_catalog()
    if len(stations) < 5000:
        raise RuntimeError(f"OSCAR catalog unexpectedly small: {len(stations)} stations")
    payload = build_payload(datetime.now(timezone.utc), stations)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    app()
