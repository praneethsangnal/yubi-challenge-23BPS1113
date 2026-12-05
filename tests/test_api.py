import json
import threading
import urllib.error
import urllib.request

import pytest
from helpers import ROOT, plain, read

from bondpx.api import make_server


@pytest.fixture(scope="module")
def base():
    server = make_server(("127.0.0.1", 0), {"ok": True})
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


# Talk to the local server directly even where an HTTP proxy is configured.
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(url, body=None):
    try:
        with opener.open(url, data=body, timeout=30) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


def test_price_and_elasticity(base):
    body = {"market": read("market.json"), "bond": plain(), "quote_type": "yield", "quote": 0.08}
    status, _, raw = call(base + "/api/price", json.dumps(body).encode())
    out = json.loads(raw)
    assert status == 200 and out["result"]["yield"] == 0.08 and out["flows"] and out["key_rate_durations"]
    body = {"csv": (ROOT / "data" / "demand.csv").read_text(), "issue_size": 6e8, "benchmark_yield": 0.07}
    status, _, raw = call(base + "/api/elasticity", json.dumps(body).encode())
    assert status == 200 and json.loads(raw)["clearing"]["clearing_price"] > 0


@pytest.mark.parametrize("body,expected", [
    (b"{", 400), (b'{"quote": NaN}', 400), (b"\xff\xfe", 400), (b"{}", 422), (b"[]", 422), (b'{"surprise":1}', 422),
    (b'{"market":1,"bond":2,"quote_type":3,"quote":4}', 422),
])
def test_hostile_requests_get_a_clean_error(base, body, expected):
    status, _, raw = call(base + "/api/price", body)
    assert status == expected and json.loads(raw)["error"]


def test_oversize_body_is_refused(base):
    try:
        status = call(base + "/api/price", b"a" * (3 << 20))[0]
    except (urllib.error.URLError, ConnectionError):
        return  # refused before the upload finished
    assert status == 413


def test_console_and_routes(base):
    status, headers, raw = call(base + "/")
    assert status == 200 and b"bondpx" in raw and headers["Content-Security-Policy"]
    assert call(base + "/healthz")[0] == 200
    assert call(base + "/../../etc/passwd")[0] == 404
    assert call(base + "/api/nope", b"{}")[0] == 404
