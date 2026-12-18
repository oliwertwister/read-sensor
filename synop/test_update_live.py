import unittest
from datetime import datetime, timezone
import json
import tempfile
from pathlib import Path

from update_live import build_live, decode_temperature, parse_germany, parse_international


CATALOG = {
    "10384": {"wmo": "10384", "name": "BERLIN-TEMPELHOF", "territory": "Germany", "lat": 52.467551, "lon": 13.401981},
    "04038": {"wmo": "04038", "name": "Eyrarbakki", "territory": "Iceland", "lat": 63.8692, "lon": -21.16018},
}


class LiveSynopTest(unittest.TestCase):
    def test_decodes_section_one_temperature(self) -> None:
        self.assertEqual(decode_temperature(["36///", "/0404", "10078", "20063"]), 7.8)
        self.assertEqual(decode_temperature(["36///", "/0404", "11025", "20063"]), -2.5)
        self.assertIsNone(decode_temperature(["36///", "/0404", "333", "10078"]))

    def test_parses_international_aaxx(self) -> None:
        text = "AAXX 18214\n04038 36/// /0404 10078 20063 49808 52003 333 10079 20078=\n"
        reports = parse_international(text, datetime(2026, 9, 18, 21, 8, tzinfo=timezone.utc), CATALOG)
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["wmo"], "04038")
        self.assertEqual(reports[0]["temperature_c"], 7.8)
        self.assertTrue(reports[0]["raw"].startswith("AAXX 18214 04038"))

    def test_parses_german_bufr_subset(self) -> None:
        payload = {"messages": [[
            {"key": "subsetNumber", "value": 1},
            {"key": "blockNumber", "value": 10},
            {"key": "stationNumber", "value": 384},
            {"key": "year", "value": 2026},
            {"key": "month", "value": 9},
            {"key": "day", "value": 18},
            {"key": "hour", "value": 21},
            {"key": "minute", "value": 0},
            {"key": "airTemperature", "value": 287.65},
        ]]}
        reports = parse_germany(payload, CATALOG)
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["wmo"], "10384")
        self.assertEqual(reports[0]["temperature_c"], 14.5)
        self.assertIsNone(reports[0]["raw"])

    def test_skips_invalid_bufr_dates_and_implausible_temperature(self) -> None:
        payload = {"messages": [[
            {"key": "subsetNumber", "value": 1},
            {"key": "blockNumber", "value": 10},
            {"key": "stationNumber", "value": 384},
            {"key": "year", "value": 2026},
            {"key": "month", "value": 2},
            {"key": "day", "value": 31},
            {"key": "hour", "value": 21},
            {"key": "minute", "value": 0},
            {"key": "airTemperature", "value": 287.65},
        ]]}
        self.assertEqual(parse_germany(payload, CATALOG), [])

        payload["messages"][0][5]["value"] = 28
        payload["messages"][0][-1]["value"] = float("nan")
        reports = parse_germany(payload, CATALOG)
        self.assertIsNone(reports[0]["temperature_c"])

    def test_live_builder_rejects_invalid_station_catalog_coordinates(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "stations.json"
            path.write_text(json.dumps({
                "stations": [{
                    "wmo": "10384",
                    "name": "Berlin",
                    "lat": 91,
                    "lon": 13,
                }],
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "invalid station"):
                build_live(path, datetime.now(timezone.utc))


if __name__ == "__main__":
    unittest.main()
