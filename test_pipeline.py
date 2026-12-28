"""Offline tests: simulated HTTP responses, real pandas/Pydantic/CSV/SQLite."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
import requests

import etl


def row(year=etl.START, indicator="gdp_nominal", value=100, **changes):
    data = {"country_code": "PAK", "country": "Pakistan",
            "indicator": indicator, "year": year, "value": value}
    data.update(changes)
    return data


def response(status, body=None, headers=None):
    r = requests.Response()
    r.status_code = status
    r.url = "https://api.worldbank.org/v2/country/PAK/indicator/test"
    r.headers.update(headers or {})
    r._content = json.dumps(body or {}).encode()
    return r


class PipelineTests(unittest.TestCase):
    def test_bad_rows_rejected_without_crashing(self):
        rows = [row(), row(year=etl.START - 1), row(value=-10),
                row(country_code="XX"), row(value=float("inf")),
                row(indicator="unknown"), row(value=None)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rejected.csv"
            good = etl.validate(rows, path)
            self.assertEqual(len(good), 2)
            rejected = pd.read_csv(path)
            self.assertEqual(len(rejected), 5)
            self.assertIn("year", rejected.iloc[0]["error"])
            self.assertIn("positive", rejected.iloc[1]["error"])

    def test_clean_interpolate_pivot_and_load_twice(self):
        y = etl.START
        rows = [
            row(y, value=100), row(y, value=100), row(y, value=None),
            row(y+1, value=None), row(y+2, value=300),
            row(y, "population", 1000), row(y+2, "population", 1200),
            row(y, "gdp_per_capita", 100), row(y+2, "gdp_per_capita", 120),
            row(y, "gdp_growth", -1), row(y+2, "gdp_growth", 3),
            row(y, "population_growth", 2), row(y+2, "population_growth", 2),
            row(y+2, "gdp_ppp", 500),  # Leading nulls are not extrapolated.
        ]
        final = etl.transform(etl.validate(rows))
        self.assertEqual(len(final), 3)
        self.assertEqual(final.duplicated(["country_code", "year"]).sum(), 0)
        self.assertEqual(final.loc[final.year == y+1, "gdp_nominal"].iloc[0], 200)
        self.assertTrue(pd.isna(final.iloc[0]["gdp_ppp"]))
        self.assertTrue(pd.isna(final.iloc[0]["gdp_nominal_yoy"]))
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            first = etl.load(final, directory)
            second = etl.load(final, directory)
            pd.testing.assert_frame_equal(first, second)
            with sqlite3.connect(directory / "worldbank.db") as connection:
                db = pd.read_sql("SELECT * FROM indicators", connection)
            pd.testing.assert_frame_equal(second, db, check_dtype=False)
            self.assertEqual(len(second), 3)
            self.assertNotIn("Unnamed: 0", second.columns)

    @patch("etl.time.sleep")
    def test_http_429_500_then_200(self, sleep):
        session = Mock()
        payload = [{"pages": 1}, [{"date": str(etl.START)}]]
        session.get.side_effect = [
            response(429, headers={"Retry-After": "1"}),
            response(500),
            response(200, payload),
        ]
        self.assertEqual(etl.request_page(session, "https://example.test", {}), payload)
        self.assertEqual(session.get.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    @patch("etl.time.sleep")
    def test_timeout_and_connection_error_retry(self, sleep):
        session = Mock()
        payload = [{"pages": 1}, []]
        session.get.side_effect = [
            requests.Timeout("test"),
            requests.ConnectionError("test"),
            response(200, payload),
        ]
        self.assertEqual(etl.request_page(session, "https://example.test", {}), payload)
        self.assertEqual(session.get.call_count, 3)

    @patch("etl.time.sleep")
    def test_persistent_500_gives_up(self, sleep):
        session = Mock()
        session.get.return_value = response(500)
        with self.assertRaises(requests.HTTPError):
            etl.request_page(session, "https://example.test", {})
        self.assertEqual(session.get.call_count, etl.settings.max_attempts)

    @patch("etl.time.sleep")
    def test_404_does_not_retry(self, sleep):
        session = Mock()
        session.get.return_value = response(404)
        with self.assertRaises(requests.HTTPError):
            etl.request_page(session, "https://example.test", {})
        self.assertEqual(session.get.call_count, 1)
        sleep.assert_not_called()

    def test_invalid_api_payload(self):
        session = Mock()
        session.get.return_value = response(200, [{"message": "invalid parameter"}])
        with self.assertRaises(RuntimeError):
            etl.request_page(session, "https://example.test", {})

    @patch("etl.request_page")
    def test_extract_handles_pagination_and_bad_item(self, get_page):
        item = {"countryiso3code": "PAK", "country": {"value": "Pakistan"},
                "date": str(etl.START), "value": 123}
        get_page.side_effect = lambda session, url, params: (
            [{"pages": 2}, [item]] if params["page"] == 1 else [{"pages": 2}, [None]]
        )
        raw = etl.extract()
        self.assertEqual(len(raw), len(etl.INDICATORS) * 2)
        self.assertEqual(len(etl.validate(raw)), len(etl.INDICATORS))
        self.assertEqual(get_page.call_args_list[1].args[2]["page"], 2)


if __name__ == "__main__":
    unittest.main()
