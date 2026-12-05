"""HTTP API and web console on the standard library."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources

from . import elasticity, pricing
from .bond import compile_bond
from .curve import Curve
from .engine import load_calendars
from .schema import InputError, loads, number, obj, optional_date, string

MAX_BODY = 2 << 20
MAX_QUOTES = 40  # bounds the cost of key-rate re-bootstraps per request
_STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
           "/app.css": ("app.css", "text/css")}


def price_request(doc):
    obj(doc, "request", ("market", "bond", "quote_type", "quote"), ("trade_date", "calendars"))
    quotes = doc["market"].get("quotes") if isinstance(doc["market"], dict) else None
    if isinstance(quotes, list) and len(quotes) > MAX_QUOTES:
        raise InputError("too many curve quotes for the API")
    instrument = compile_bond(doc["bond"], load_calendars(doc.get("calendars")))
    curve = Curve.from_dict(doc["market"])
    trade = optional_date(doc, "trade_date", "request") or curve.valuation_date
    settle = instrument.settlement_date(trade)
    result = pricing.price(instrument, curve, settle, string(doc["quote_type"], "quote_type"),
                           number(doc["quote"], "quote"))
    flows = instrument.view_at(settle, curve).flows
    basis = pricing.Basis.of(instrument)
    graph = []
    for k in range(-20, 21):
        y = result.yield_ + k * 0.0025
        if y > -0.5:
            v = basis.value(flows, y)[0]
            if 0 < v < 1e6:  # skip points past the discounting singularity
                graph.append({"yield": y, "clean": v - result.accrued_interest})
    return {"result": result.to_dict(),
            "flows": [{"time": f.time, "interest": f.interest, "principal": f.principal,
                       "accrual_end": f.end.isoformat(), "pay_date": f.pay.isoformat()} for f in flows],
            "key_rate_durations": pricing.key_rate_durations(instrument, curve, result),
            "price_yield": graph, "curve": curve.points()}


def elasticity_request(doc):
    obj(doc, "request", ("csv", "issue_size", "benchmark_yield"))
    model = elasticity.fit(elasticity.read_csv(string(doc["csv"], "csv")))
    out = {"model": model.to_dict()}
    try:
        out["clearing"] = model.clearing_price(number(doc["issue_size"], "issue_size"),
                                               number(doc["benchmark_yield"], "benchmark_yield"))
    except InputError as exc:
        out["clearing_error"] = str(exc)
    return out


_ROUTES = {"/api/price": price_request, "/api/elasticity": elasticity_request}


def make_server(address, samples):
    web = resources.files(__package__) / "web"

    class Handler(BaseHTTPRequestHandler):
        timeout = 15  # seconds a client may stall

        def log_message(self, *args):
            pass

        def _send(self, status, body, content_type="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status, value):
            try:
                body = json.dumps(value, allow_nan=False)
            except ValueError:
                status, body = 422, '{"error":"result is not finite"}'
            self._send(status, body.encode())

        def do_GET(self):
            if self.path in _STATIC:
                name, kind = _STATIC[self.path]
                self._send(200, (web / name).read_bytes(), kind)
            elif self.path == "/healthz":
                self._json(200, {"status": "ok"})
            elif self.path == "/api/sample":
                self._json(200, samples)
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            route = _ROUTES.get(self.path)
            if route is None:
                return self._json(404, {"error": "not found"})
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self._json(411, {"error": "Content-Length required"})
            if not 0 <= length <= MAX_BODY:
                self.close_connection = True
                return self._json(413, {"error": "body too large"})
            try:
                doc = loads(self.rfile.read(length).decode("utf-8"))
            except (InputError, UnicodeDecodeError) as exc:
                return self._json(400, {"error": str(exc)})
            try:
                self._json(200, route(doc))
            except InputError as exc:
                self._json(422, {"error": str(exc)})
            except Exception as exc:  # never leak a traceback to the client
                self.log_error("internal error: %r", exc)
                self._json(500, {"error": "internal error"})

    return ThreadingHTTPServer(address, Handler)
