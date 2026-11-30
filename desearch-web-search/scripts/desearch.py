#!/usr/bin/env python3
"""
Desearch Web Search CLI - Real-time SERP-style web search.

Usage:
    desearch web "<query>" [options]

Environment:
    DESEARCH_API_KEY - Required API key from desearch.ai
"""

import argparse
import json
import os
import sys
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

DESEARCH_BASE = "https://api.desearch.ai"


class NoRedirects(HTTPRedirectHandler):
    """Never forward an authenticated request to a redirect destination."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise URLError("API redirects are disabled")


def redact_response(value, api_key):
    """Keep a reflected credential out of the CLI's returned response."""
    if isinstance(value, str):
        return value.replace(api_key, "[REDACTED]")
    if isinstance(value, list):
        return [redact_response(item, api_key) for item in value]
    if isinstance(value, dict):
        return {
            redact_response(key, api_key): redact_response(item, api_key)
            for key, item in value.items()
        }
    return value


def get_api_key() -> str:
    key = os.environ.get("DESEARCH_API_KEY")
    if not key:
        print("Error: DESEARCH_API_KEY environment variable not set", file=sys.stderr)
        print("Get your key at https://console.desearch.ai", file=sys.stderr)
        sys.exit(1)
    return key


def api_request(
    method: str, path: str, params: dict = None, body: dict = None
) -> dict | str:
    # This client exposes one operation. Check before reading the credential;
    # neither callers nor environment variables may select another endpoint.
    if (
        DESEARCH_BASE != "https://api.desearch.ai"
        or method != "GET"
        or path != "/web"
        or body
    ):
        return {"error": "Only HTTPS GET /web on api.desearch.ai is allowed"}
    api_key = get_api_key()
    url = "https://api.desearch.ai/web"

    if method == "GET" and params:
        filtered = {k: v for k, v in params.items() if v is not None}
        if filtered:
            url = f"{url}?{urlencode(filtered, doseq=True)}"

    headers = {
        "Authorization": f"{api_key}",
        "Content-Type": "application/json",
        "User-Agent": "Desearch-Clawdbot/1.0",
    }

    try:
        req = Request(url, headers=headers, method="GET")
        # Ignore proxy environment variables and reject every redirect, even
        # same-host redirects. TLS certificate verification stays enabled.
        opener = build_opener(ProxyHandler({}), NoRedirects())
        with opener.open(req, timeout=60) as response:
            raw = response.read().decode()
            try:
                return redact_response(json.loads(raw), api_key)
            except json.JSONDecodeError:
                return redact_response(raw, api_key)
    except HTTPError as e:
        # Remote bodies/reasons and transport exception messages can reflect
        # request headers. Return only a status code, never that untrusted text.
        return {"error": f"HTTP {e.code}"}
    except (URLError, OSError, ValueError, HTTPException):
        return {"error": "Connection failed"}


def cmd_web(args):
    params = {
        "query": args.query,
        "start": args.start,
    }
    return api_request("GET", "/web", params=params)


def format_web_results(data):
    lines = []
    if isinstance(data, str):
        return data
    if isinstance(data, dict) and "error" in data:
        return f"Error: {data['error']}"

    results = data.get("organic_results", data.get("results", []))
    if not isinstance(results, list):
        results = []

    lines.append("=== Web Results ===")
    for i, r in enumerate(results[:10], 1):
        lines.append(f"\n{i}. {r.get('title', 'No title')}")
        lines.append(f"   {r.get('link', r.get('url', ''))}")
        snippet = r.get("snippet", r.get("description", ""))
        if snippet:
            lines.append(f"   {snippet[:200]}")

    return "\n".join(lines) if lines else "No results found."


def main():
    parser = argparse.ArgumentParser(
        description="Desearch Web Search CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("command", choices=["web"], help="Command to execute")
    parser.add_argument("query", help="Search query")

    parser.add_argument(
        "--start",
        type=int,
        default=0,
        help="Pagination offset (default: 0)",
    )

    args = parser.parse_args()
    results = cmd_web(args)

    if isinstance(results, str):
        print(results)
    else:
        print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
