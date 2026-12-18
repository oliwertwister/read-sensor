#!/usr/bin/env python3
"""Regression tests for retrying transient forecast-data download failures."""
from __future__ import annotations

import io
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError

from read_sensor.cli.model import render_icon_synoptic as synoptic


class FetchBytesTest(unittest.TestCase):
    def test_retries_transient_network_failure(self) -> None:
        response = io.BytesIO(b"forecast data")
        with (
            mock.patch.object(
                synoptic,
                "urlopen",
                side_effect=[TimeoutError("temporary outage"), response],
            ) as urlopen,
            mock.patch.object(synoptic, "record_transfer") as record_transfer,
            mock.patch.object(synoptic.time, "sleep") as sleep,
        ):
            payload = synoptic.fetch_bytes("https://example.test/forecast")

        self.assertEqual(payload, b"forecast data")
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(1)
        record_transfer.assert_called_once()

    def test_retries_transient_http_error(self) -> None:
        failure = HTTPError(
            "https://example.test/forecast",
            503,
            "service unavailable",
            hdrs=None,
            fp=io.BytesIO(),
        )
        response = io.BytesIO(b"forecast data")
        with (
            mock.patch.object(synoptic, "urlopen", side_effect=[failure, response]) as urlopen,
            mock.patch.object(synoptic, "record_transfer"),
            mock.patch.object(synoptic.time, "sleep") as sleep,
        ):
            payload = synoptic.fetch_bytes("https://example.test/forecast")

        self.assertEqual(payload, b"forecast data")
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_raises_after_retry_budget_is_exhausted(self) -> None:
        failure = URLError("temporary outage")
        with (
            mock.patch.object(synoptic, "urlopen", side_effect=failure) as urlopen,
            mock.patch.object(synoptic, "record_transfer"),
            mock.patch.object(synoptic.time, "sleep") as sleep,
        ):
            with self.assertRaises(URLError) as raised:
                synoptic.fetch_bytes("https://example.test/forecast")

        self.assertIs(raised.exception, failure)
        self.assertEqual(urlopen.call_count, synoptic.RETRY_ATTEMPTS)
        self.assertEqual(sleep.call_count, synoptic.RETRY_ATTEMPTS - 1)

    def test_does_not_retry_permanent_http_error(self) -> None:
        failure = HTTPError(
            "https://example.test/forecast",
            404,
            "not found",
            hdrs=None,
            fp=None,
        )
        with (
            mock.patch.object(synoptic, "urlopen", side_effect=failure) as urlopen,
            mock.patch.object(synoptic.time, "sleep") as sleep,
        ):
            with self.assertRaises(HTTPError):
                synoptic.fetch_bytes("https://example.test/forecast")

        urlopen.assert_called_once()
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
