"""HTTP-level checks of api/main.py. Uses real FastAPI TestClient when available,
otherwise the fake_fastapi shim. Returns a list of failure strings (empty = pass)."""
import importlib
import sys


def routes_caller(routes):
    """(method, path, query=None, body=None, headers=None) -> (status, data) over a route table.
    Shared by the real-FastAPI and stand-in paths, so the stand-in tests exercise this exact signature."""
    from tests import fake_fastapi as ff

    def call(method, path, query=None, body=None, headers=None):
        return ff.call_routes(routes, method, path, query, body, headers)
    return call


def _client():
    """Best available way to drive api/main.py, in order:
    1. real FastAPI + TestClient            (needs httpx, or httpx2 on newer Starlette)
    2. real FastAPI, route table called directly (still validates the real decorators/signatures)
    3. built-in stand-in for FastAPI        (when FastAPI is not installed at all)"""
    from tests import fake_fastapi as ff
    try:
        import fastapi  # noqa: F401
        have_fastapi = True
    except ImportError:
        have_fastapi = False

    if have_fastapi:
        main = importlib.import_module("api.main")
        try:
            from fastapi.testclient import TestClient
            tc = TestClient(main.app)

            def call(method, path, query=None, body=None, headers=None):
                r = tc.request(method, path, params=query, json=body, headers=headers)
                return r.status_code, (r.json() if r.content else None)
            return call, "real FastAPI TestClient", main
        except Exception as exc:               # RuntimeError/ImportError: TestClient's HTTP client missing
            routes = ff.real_routes(main.app)
            note = f"real FastAPI route table, called directly (TestClient unavailable: {str(exc).splitlines()[0][:70]})"
            return routes_caller(routes), note, main

    for m in ("fastapi", "fastapi.staticfiles", "api.main"):
        sys.modules.pop(m, None)
    ff.install()
    main = importlib.import_module("api.main")
    return routes_caller(main.app.routes), "fake_fastapi shim", main


def run():
    from core import config
    call, mode, main = _client()
    bad = []

    def expect(label, got, want_status, pred=lambda d: True):
        status, data = got
        if status != want_status or not pred(data):
            bad.append(f"{label}: got {status} {str(data)[:150]}")

    config.API_TOKEN = ""
    expect("health", call("GET", "/api/health"), 200, lambda d: d["last_date"])
    expect("fields", call("GET", "/api/fields", {"timeframe": "daily"}), 200, lambda d: len(d["fields"]) > 50)
    expect("bad timeframe -> 400", call("GET", "/api/fields", {"timeframe": "hourly"}), 400)
    d = {"all": [{"left": "tt_pass", "op": "==", "right": 1}], "sort": {"by": "rs_rating"}}
    expect("preview", call("POST", "/api/scan/preview", body={"definition": d}), 200, lambda x: x["count"] > 0)
    expect("compile", call("POST", "/api/scan/compile", body={"definition": d}), 200, lambda x: "WITH base" in x["sql"])
    expect("invalid field -> 400", call("POST", "/api/scan/preview",
           body={"definition": {"all": [{"left": "nope", "op": ">", "right": 1}]}}), 400)
    expect("sql injection attempt -> 400", call("POST", "/api/scan/preview",
           body={"definition": {"all": [{"left": "close; DROP TABLE daily", "op": ">", "right": 1}]}}), 400)

    expect("create", call("POST", "/api/scans", body={"name": "wiring-test", "definition": d, "alert_enabled": True}),
           200, lambda x: x["id"] and x["run"]["error"] is None)
    expect("duplicate name -> 400", call("POST", "/api/scans", body={"name": "wiring-test", "definition": d}), 400)
    sid = call("GET", "/api/scans")[1]
    sid = next(s["id"] for s in sid if s["name"] == "wiring-test")
    expect("get", call("GET", f"/api/scans/{sid}"), 200, lambda x: x["alert_enabled"] == 1)
    runs = call("GET", f"/api/scans/{sid}/runs")
    expect("runs", runs, 200, lambda x: len(x["runs"]) > 100)
    date = runs[1]["runs"][0]["run_date"]
    expect("results", call("GET", f"/api/scans/{sid}/results/{date}"), 200, lambda x: "rows" in x and "dropped" in x)
    expect("symbols", call("GET", f"/api/scans/{sid}/symbols"), 200, lambda x: x["symbols"])
    expect("stats", call("GET", f"/api/scans/{sid}/stats"), 200, lambda x: "5" in {str(k) for k in x["horizons"]})
    expect("run backfill", call("POST", f"/api/scans/{sid}/run", {"mode": "backfill"}), 200)
    expect("bad mode -> 400", call("POST", f"/api/scans/{sid}/run", {"mode": "zzz"}), 400)
    expect("update alert", call("PUT", f"/api/scans/{sid}", body={"alert_enabled": False}), 200,
           lambda x: x["history_reset"] is False)
    expect("update def resets", call("PUT", f"/api/scans/{sid}", body={"definition": {
        "all": [{"left": "rs_rating", "op": ">=", "right": 90}]}}), 200, lambda x: x["history_reset"] is True)
    sym = call("GET", f"/api/scans/{sid}/symbols")[1]["symbols"][0]["symbol"]
    expect("ohlc", call("GET", f"/api/symbols/{sym}/ohlc", {"timeframe": "weekly"}), 200, lambda x: x["candles"])
    expect("ohlc unknown -> 404", call("GET", "/api/symbols/NOPE/ohlc"), 404)
    expect("symbol scans", call("GET", f"/api/symbols/{sym}/scans"), 200)
    expect("presets", call("GET", "/api/presets"), 200, lambda x: len(x) >= 15)
    expect("presets install (idempotent)", call("POST", "/api/presets/install", body={}), 200,
           lambda x: len(x["installed"]) + len(x["skipped"]) >= 15)
    expect("delete", call("DELETE", f"/api/scans/{sid}"), 200)
    expect("deleted -> 404", call("GET", f"/api/scans/{sid}"), 404)

    config.API_TOKEN = "s3cret"
    expect("auth missing -> 401", call("GET", "/api/health"), 401)
    expect("auth wrong -> 401", call("GET", "/api/health", headers={"X-API-Token": "x"}), 401)
    expect("auth header ok", call("GET", "/api/health", headers={"X-API-Token": "s3cret"}), 200)
    expect("auth bearer ok", call("GET", "/api/health", headers={"Authorization": "Bearer s3cret"}), 200)
    config.API_TOKEN = ""
    return mode, bad
