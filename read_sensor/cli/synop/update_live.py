#!/usr/bin/env python3
"""Build a recent worldwide SYNOP layer for the interactive map."""

from __future__ import annotations

import sys
import bz2
import concurrent.futures
import json
import math
import re
import time
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, TypeGuard
from urllib.request import Request, urlopen

import typer

app = typer.Typer(rich_markup_mode=None)

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from monitor.telemetry import record_transfer

INTL_BASE = "https://opendata.dwd.de/weather/weather_reports/synoptic/international/"
DE_BASE = "https://opendata.dwd.de/weather/weather_reports/synoptic/germany/json/"
USER_AGENT = "read-sensor/1.4 SYNOP live map"
LOOKBACK = timedelta(hours=2, minutes=20)
INTL_FILE_RE = re.compile(r'href="(gda01-synop-(\d{12})\.txt)"')
DE_FILE_RE = re.compile(r'href="([^\"]*_(\d{14})_[^\"]+\.json\.bz2)"')
AAXX_RE = re.compile(r"\bAAXX\s+(\d{5})\b")
SECTION_RE = re.compile(r"\b(?:AAXX|BBXX|OOXX)\b")


def fetch_bytes(url: str, timeout: int = 30) -> bytes:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    started = time.perf_counter()
    with urlopen(request, timeout=timeout) as response:
        payload = response.read()
    record_transfer(url, len(payload), time.perf_counter() - started)
    return payload


def iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def observation_time(timecode: str, file_time: datetime) -> datetime:
    day = int(timecode[:2])
    hour = int(timecode[2:4])
    candidates = []
    for month_delta in (-1, 0, 1):
        month_index = file_time.month - 1 + month_delta
        year = file_time.year + month_index // 12
        month = month_index % 12 + 1
        try:
            candidates.append(datetime(year, month, day, hour, tzinfo=timezone.utc))
        except ValueError:
            pass
    return min(candidates, key=lambda candidate: abs((candidate - file_time).total_seconds()))


def decode_temperature(groups: list[str]) -> float | None:
    section = 1
    for group in groups:
        if group in {"222", "333", "444", "555"}:
            section = int(group[0])
            continue
        if section == 1 and re.fullmatch(r"1[01]\d{3}", group):
            sign = -1 if group[1] == "1" else 1
            return sign * int(group[2:]) / 10
    return None


def parse_international(text: str, file_time: datetime, catalog: dict[str, dict]) -> list[dict]:
    clean = text.replace("\r", "\n").replace("\x01", "\n").replace("\x03", "\n")
    reports = []
    headers = list(AAXX_RE.finditer(clean))
    for header in headers:
        timecode = header.group(1)
        next_section = SECTION_RE.search(clean, header.end())
        segment = clean[header.end(): next_section.start() if next_section else len(clean)]
        observed = observation_time(timecode, file_time)
        for part in segment.split("="):
            normalized = " ".join(part.split())
            match = re.match(r"^(\d{5})\s+(.+)$", normalized)
            if not match:
                continue
            wmo = match.group(1)
            station = catalog.get(wmo)
            if not station:
                continue
            groups = match.group(2).split()
            if not groups or groups[0] == "NIL":
                continue
            reports.append({
                **station,
                "observation_time": iso_utc(observed),
                "temperature_c": decode_temperature(groups),
                "raw": f"AAXX {timecode} {normalized}=",
                "source": "DWD international SYNOP",
            })
    return reports


def key_value_pairs(obj: object) -> Iterator[tuple[str, object]]:
    if isinstance(obj, dict):
        if isinstance(obj.get("key"), str) and "value" in obj:
            yield obj["key"], obj.get("value")
        for value in obj.values():
            yield from key_value_pairs(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from key_value_pairs(value)


def bufr_subsets(payload: object) -> list[dict[str, list[object]]]:
    if not isinstance(payload, dict):
        raise ValueError("German SYNOP JSON root must be an object")
    subsets = []
    current = None
    for key, value in key_value_pairs(payload):
        if key == "subsetNumber":
            if current:
                subsets.append(current)
            current = {}
        if current is not None:
            current.setdefault(key, []).append(value)
    if current:
        subsets.append(current)
    return subsets


def first_value(
    record: dict[str, list[object]],
    key: str,
) -> object | None:
    return next((value for value in record.get(key, []) if value is not None), None)


def is_finite_number(value: object) -> TypeGuard[int | float]:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def is_integer_number(value: object) -> bool:
    return is_finite_number(value) and int(value) == value


def parse_germany(payload: dict, catalog: dict[str, dict]) -> list[dict]:
    reports = []
    for record in bufr_subsets(payload):
        block = first_value(record, "blockNumber")
        station_number = first_value(record, "stationNumber")
        if (
            not is_integer_number(block) or not is_integer_number(station_number)
            or not 0 <= block <= 99 or not 0 <= station_number <= 999
        ):
            continue
        wmo = f"{int(block):02d}{int(station_number):03d}"
        station = catalog.get(wmo)
        if not station:
            continue
        values = {key: first_value(record, key) for key in ("year", "month", "day", "hour", "minute")}
        if not all(is_integer_number(value) for value in values.values()):
            continue
        try:
            observed = datetime(
                int(values["year"]), int(values["month"]), int(values["day"]),
                int(values["hour"]), int(values["minute"]), tzinfo=timezone.utc,
            )
        except ValueError:
            continue
        temp_k = first_value(record, "airTemperature")
        temp_c = (
            round(float(temp_k) - 273.15, 1)
            if is_finite_number(temp_k) and 150 <= temp_k <= 350
            else None
        )
        reports.append({
            **station,
            "observation_time": iso_utc(observed),
            "temperature_c": temp_c,
            "raw": None,
            "source": "DWD Germany SYNOP BUFR",
        })
    return reports


def recent_files(index: str, regex: re.Pattern, stamp_format: str, now: datetime) -> list[tuple[str, datetime]]:
    cutoff = now - LOOKBACK
    upper = now + timedelta(minutes=10)
    rows = []
    for name, stamp in regex.findall(index):
        try:
            timestamp = datetime.strptime(stamp, stamp_format).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if cutoff <= timestamp <= upper:
            rows.append((name, timestamp))
    return rows


def newest_by_station(reports: list[dict]) -> dict[str, dict]:
    newest = {}
    for report in reports:
        previous = newest.get(report["wmo"])
        if not previous or report["observation_time"] > previous["observation_time"]:
            newest[report["wmo"]] = report
        elif previous and report["observation_time"] == previous["observation_time"]:
            if not previous.get("raw") and report.get("raw"):
                newest[report["wmo"]] = report
    return newest


def build_live(catalog_path: Path, now: datetime) -> dict:
    catalog_payload = json.loads(catalog_path.read_text(encoding="utf-8"))
    if not isinstance(catalog_payload, dict) or not isinstance(catalog_payload.get("stations"), list):
        raise ValueError("SYNOP station catalog must contain a stations list")
    catalog = {}
    for station in catalog_payload["stations"]:
        if (
            not isinstance(station, dict) or
            not isinstance(station.get("wmo"), str) or
            not re.fullmatch(r"\d{5}", station["wmo"]) or
            not isinstance(station.get("name"), str) or
            not is_finite_number(station.get("lat")) or
            not is_finite_number(station.get("lon")) or
            not -90 <= station["lat"] <= 90 or
            not -180 <= station["lon"] <= 180
        ):
            raise ValueError("SYNOP station catalog contains an invalid station")
        catalog[station["wmo"]] = station

    intl_index = fetch_bytes(INTL_BASE).decode("utf-8", errors="replace")
    de_index = fetch_bytes(DE_BASE).decode("utf-8", errors="replace")
    intl_files = recent_files(intl_index, INTL_FILE_RE, "%Y%m%d%H%M", now)
    de_files = recent_files(de_index, DE_FILE_RE, "%Y%m%d%H%M%S", now)

    reports = []

    def fetch_intl(entry: tuple[str, datetime]) -> list[dict]:
        name, stamp = entry
        text = fetch_bytes(INTL_BASE + name, timeout=25).decode("ascii", errors="replace")
        return parse_international(text, stamp, catalog)

    def fetch_de(entry: tuple[str, datetime]) -> list[dict]:
        name, _ = entry
        raw = fetch_bytes(DE_BASE + name, timeout=25)
        return parse_germany(json.loads(bz2.decompress(raw).decode("utf-8", errors="replace")), catalog)

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(fetch_intl, entry) for entry in intl_files]
        futures += [executor.submit(fetch_de, entry) for entry in de_files]
        for future in concurrent.futures.as_completed(futures):
            try:
                reports.extend(future.result())
            except Exception as exc:
                print(f"warning: live SYNOP source failed: {type(exc).__name__}: {exc}")

    newest = newest_by_station(reports)
    stations = sorted(newest.values(), key=lambda station: station["wmo"])
    return {
        "generated_at": iso_utc(now),
        "lookback_minutes": int(LOOKBACK.total_seconds() // 60),
        "station_count": len(stations),
        "temperature_count": sum(station.get("temperature_c") is not None for station in stations),
        "stations": stations,
    }


@app.command()
def main(
    catalog: Annotated[Path, typer.Option()] = Path("synop/stations.json"),
    output: Annotated[Path, typer.Option()] = Path("synop/output/live.json"),
) -> None:
    payload = build_live(catalog, datetime.now(timezone.utc))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    app()
