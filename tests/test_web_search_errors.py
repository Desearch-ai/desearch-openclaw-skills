"""Regression checks for the web CLI's request and decoding errors."""

import contextlib
import importlib.util
import io
import json
import os
import sys
import unittest
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

SCRIPT = Path(__file__).resolve().parents[1] / "desearch-web-search/scripts/desearch.py"


class WebSearchErrorsTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("web_search_errors", SCRIPT)
        self.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.script)
        self.env = patch.dict(os.environ, {"DESEARCH_API_KEY": "unit-test-placeholder"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def request(self):
        return self.script.api_request("GET", "/web")

    def test_optional_arguments_and_search_request_are_preserved(self):
        with patch.object(self.script, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value.read.return_value = (
                b'{"results": []}'
            )
            result = self.script.api_request(
                "GET", "/web", {"query": "space & science", "start": 10, "unused": None}
            )
        self.assertEqual(result, {"results": []})
        request = open_url.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "https://api.desearch.ai/web?query=space+%26+science&start=10",
        )
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), "unit-test-placeholder")
        self.assertEqual(open_url.call_args.kwargs, {"timeout": 60})

    def test_success_json_and_non_json_payloads_are_preserved(self):
        for raw, expected in (
            (b'{"results": []}', {"results": []}),
            (b"not JSON", "not JSON"),
        ):
            with (
                self.subTest(raw=raw),
                patch.object(self.script, "urlopen") as open_url,
            ):
                open_url.return_value.__enter__.return_value.read.return_value = raw
                self.assertEqual(self.request(), expected)

    def test_http_json_and_non_json_errors_are_preserved(self):
        for raw, expected in (
            (b'{"error": "denied"}', {"error": "denied"}),
            (b"denied", {"error": "HTTP 403: Forbidden", "details": "denied"}),
            (b"", {"error": "HTTP 403: Forbidden", "details": ""}),
        ):
            with self.subTest(raw=raw):
                error = HTTPError(
                    "https://api.desearch.ai/web", 403, "Forbidden", {}, io.BytesIO(raw)
                )
                with patch.object(self.script, "urlopen", side_effect=error):
                    self.assertEqual(self.request(), expected)

    def test_http_error_without_body_is_preserved(self):
        error = HTTPError("https://api.desearch.ai/web", 500, "Server error", {}, None)
        with patch.object(self.script, "urlopen", side_effect=error):
            self.assertEqual(
                self.request(), {"error": "HTTP 500: Server error", "details": ""}
            )

    def test_http_integer_digit_limit_preserves_cli_error_fallback(self):
        self.addCleanup(sys.set_int_max_str_digits, sys.get_int_max_str_digits())
        sys.set_int_max_str_digits(4300)
        raw = '{"number":' + "1" * 4301 + "}"
        error = HTTPError(
            "https://api.desearch.ai/web",
            503,
            "Unavailable",
            {},
            io.BytesIO(raw.encode()),
        )
        with (
            patch.object(self.script, "urlopen", side_effect=error),
            patch.object(sys, "argv", [str(SCRIPT), "web", "example"]),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertIsNone(self.script.main())
        self.assertEqual(
            json.loads(stdout.getvalue()),
            {"error": "HTTP 503: Unavailable", "details": raw},
        )
        self.assertEqual(stderr.getvalue(), "")

    def test_url_error_retains_connection_prefix(self):
        with patch.object(self.script, "urlopen", side_effect=URLError("offline")):
            self.assertEqual(self.request(), {"error": "Connection failed: offline"})

    def test_expected_request_errors_remain_error_objects(self):
        for error in (
            TimeoutError("timeout"),
            OSError("read failed"),
            ValueError("unknown url type"),
        ):
            with (
                self.subTest(error=type(error).__name__),
                patch.object(self.script, "urlopen", side_effect=error),
            ):
                self.assertEqual(self.request(), {"error": str(error)})

    def test_malformed_url_is_handled_before_network(self):
        with (
            patch.object(self.script, "DESEARCH_BASE", "invalid"),
            patch.object(self.script, "urlopen") as open_url,
        ):
            self.assertIn("unknown url type", self.request()["error"])
            open_url.assert_not_called()

    def test_incomplete_response_is_handled(self):
        error = IncompleteRead(b"partial", 12)
        with patch.object(self.script, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value.read.side_effect = error
            self.assertEqual(self.request(), {"error": str(error)})

    def test_invalid_utf8_success_response_is_handled(self):
        with patch.object(self.script, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value.read.return_value = b"\xff"
            self.assertIn("decode", self.request()["error"])

    def test_unexpected_request_errors_propagate(self):
        for error in (TypeError("unexpected type"), RuntimeError("unexpected state")):
            with (
                self.subTest(error=type(error).__name__),
                patch.object(self.script, "urlopen", side_effect=error),
                self.assertRaises(type(error)),
            ):
                self.request()

    def test_unexpected_http_json_parser_errors_propagate(self):
        error = HTTPError(
            "https://api.desearch.ai/web", 403, "Forbidden", {}, io.BytesIO(b"{}")
        )
        with (
            patch.object(self.script, "urlopen", side_effect=error),
            patch.object(json, "loads", side_effect=TypeError("parser bug")),
            self.assertRaises(TypeError),
        ):
            self.request()

    def test_missing_key_exits_without_network(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(self.script, "urlopen") as open_url,
        ):
            with (
                contextlib.redirect_stderr(io.StringIO()) as stderr,
                self.assertRaises(SystemExit) as raised,
            ):
                self.request()
            self.assertEqual(raised.exception.code, 1)
            self.assertIn(
                "DESEARCH_API_KEY environment variable not set", stderr.getvalue()
            )
            open_url.assert_not_called()


if __name__ == "__main__":
    unittest.main()
