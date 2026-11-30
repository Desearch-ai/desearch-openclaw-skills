import importlib.util
import io
import json
import secrets
import unittest
from email.message import Message
from http.client import HTTPException
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, ProxyHandler, build_opener
from urllib.response import addinfourl

SCRIPT = Path(__file__).resolve().parents[1] / "desearch-web-search/scripts/desearch.py"


class WebSearchTransportTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("web_search_transport", SCRIPT)
        self.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.script)
        self.canary = secrets.token_urlsafe(32)
        self.environment = patch.dict(
            self.script.os.environ,
            {
                "DESEARCH_API_KEY": self.canary,
                "UNRELATED_CREDENTIAL": "unrelated-value",
            },
            clear=True,
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def run_transport(self, status=200, body=b'{"data": []}', location=None):
        requests = []
        handlers_seen = []

        class FakeHTTPS(HTTPSHandler):
            def https_open(self, request):
                requests.append(request)
                headers = Message()
                if location is not None:
                    headers["Location"] = location
                response = addinfourl(
                    io.BytesIO(body), headers, request.full_url, status
                )
                response.msg = "synthetic response"
                return response

        def configured_opener(*handlers):
            handlers_seen.extend(handlers)
            return build_opener(*handlers, FakeHTTPS())

        with patch.object(self.script, "build_opener", side_effect=configured_opener):
            result = self.script.api_request(
                "GET", "/web", {"query": "test & query", "start": 10}
            )
        return result, requests, handlers_seen

    def test_only_fixed_https_endpoint_and_required_key_are_sent(self):
        result, requests, handlers = self.run_transport()
        self.assertEqual(result, {"data": []})
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(
            request.full_url,
            "https://api.desearch.ai/web?query=test+%26+query&start=10",
        )
        self.assertEqual(request.get_header("Authorization"), self.canary)
        self.assertNotIn("unrelated-value", str(request.header_items()))
        self.assertIsNone(request.data)
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(
            next(h for h in handlers if isinstance(h, ProxyHandler)).proxies, {}
        )

    def test_all_redirect_codes_and_targets_stop_before_a_second_request(self):
        for code in (301, 302, 303, 307, 308):
            for target in (
                "https://other.invalid/web",
                "http://api.desearch.ai/web",
                "/web?start=20",
            ):
                with self.subTest(code=code, target=target):
                    result, requests, _ = self.run_transport(code, location=target)
                    self.assertEqual(result, {"error": "Connection failed"})
                    self.assertEqual(len(requests), 1)

    def test_invalid_endpoint_rejected_before_reading_key_or_network(self):
        for method, path, body in (
            ("GET", "//other.invalid/web", None),
            ("GET", "/web/../other", None),
            ("GET", "/web?query=extra", None),
            ("POST", "/web", {"query": "test"}),
            ("GET", "https://other.invalid/web", None),
        ):
            with (
                self.subTest(method=method, path=path),
                patch.object(self.script, "get_api_key") as key,
                patch.object(self.script, "build_opener") as network,
            ):
                self.assertIn("error", self.script.api_request(method, path, body=body))
                key.assert_not_called()
                network.assert_not_called()
        with (
            patch.object(self.script, "DESEARCH_BASE", "http://api.desearch.ai"),
            patch.object(self.script, "get_api_key") as key,
        ):
            self.assertIn("error", self.script.api_request("GET", "/web"))
            key.assert_not_called()

    def test_http_error_does_not_echo_reflected_key_or_reason(self):
        result, _, _ = self.run_transport(403, self.canary.encode())
        self.assertEqual(result, {"error": "HTTP 403"})
        self.assertNotIn(self.canary, json.dumps(result))

    def test_transport_exceptions_do_not_echo_sensitive_messages(self):
        for exception in (
            URLError(self.canary),
            OSError(self.canary),
            ValueError(self.canary),
            HTTPException(self.canary),
            HTTPError(
                "https://api.desearch.ai/web",
                502,
                self.canary,
                {},
                io.BytesIO(self.canary.encode()),
            ),
        ):
            with (
                self.subTest(exception=type(exception).__name__),
                patch.object(self.script, "build_opener") as opener,
            ):
                opener.return_value.open.side_effect = exception
                result = self.script.api_request("GET", "/web")
                self.assertNotIn(self.canary, json.dumps(result))
                self.assertIn("error", result)

    def test_success_json_and_plain_text_redact_reflected_key(self):
        for body in (
            json.dumps({self.canary: [self.canary]}).encode(),
            self.canary.encode(),
        ):
            result, _, _ = self.run_transport(body=body)
            self.assertNotIn(self.canary, json.dumps(result))
            self.assertIn("[REDACTED]", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
