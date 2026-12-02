"""FastAPI wrapper: routing, auth and error mapping only. Logic lives in service.py.

    uvicorn api.main:app --host 127.0.0.1 --port 8000
"""
from pathlib import Path

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query
from fastapi.staticfiles import StaticFiles

from core import config, db
from scans.compiler import ScanError
from . import service

app = FastAPI(title="nse-screener", docs_url="/api/docs", openapi_url="/api/openapi.json")


# ------------------------------------------------------------------ deps
def auth(authorization: str = Header(default=""), x_api_token: str = Header(default="")):
    if not config.API_TOKEN:
        return
    supplied = x_api_token or authorization.removeprefix("Bearer ").strip()
    if supplied != config.API_TOKEN:
        raise HTTPException(status_code=401, detail="invalid or missing API token")


def ro():
    try:
        conn = db.connect_ro()
    except Exception:
        raise HTTPException(status_code=503, detail="database not built yet - run the worker first")
    try:
        yield conn
    finally:
        conn.close()


def rw():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


def guard(fn, *args, **kwargs):
    """Map domain errors to HTTP codes."""
    try:
        return fn(*args, **kwargs)
    except ScanError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'\""))


# ------------------------------------------------------------------ routes
@app.get("/api/health")
def health(conn=Depends(ro), _=Depends(auth)):
    return guard(service.health, conn)


@app.get("/api/fields")
def fields(timeframe: str = Query("daily"), conn=Depends(ro), _=Depends(auth)):
    return guard(service.fields, conn, timeframe)


@app.post("/api/scan/preview")
def preview(payload: dict = Body(...), conn=Depends(ro), _=Depends(auth)):
    return guard(service.preview, conn, payload.get("definition"), payload.get("date"))


@app.post("/api/scan/compile")
def compile_scan(payload: dict = Body(...), conn=Depends(ro), _=Depends(auth)):
    return guard(service.compile_only, conn, payload.get("definition"))


@app.get("/api/scans")
def scans_list(conn=Depends(ro), _=Depends(auth)):
    return guard(service.scans_list, conn)


@app.post("/api/scans")
def scans_create(payload: dict = Body(...), conn=Depends(rw), _=Depends(auth)):
    return guard(service.scan_create, conn, payload)


@app.get("/api/scans/{scan_id}")
def scans_get(scan_id: str, conn=Depends(ro), _=Depends(auth)):
    return guard(service.scan_get, conn, scan_id)


@app.put("/api/scans/{scan_id}")
def scans_update(scan_id: str, payload: dict = Body(...), conn=Depends(rw), _=Depends(auth)):
    return guard(service.scan_update, conn, scan_id, payload)


@app.delete("/api/scans/{scan_id}")
def scans_delete(scan_id: str, conn=Depends(rw), _=Depends(auth)):
    return guard(service.scan_delete, conn, scan_id)


@app.post("/api/scans/{scan_id}/run")
def scans_run(scan_id: str, mode: str = Query("auto"), conn=Depends(rw), _=Depends(auth)):
    return guard(service.scan_run, conn, scan_id, mode)


@app.get("/api/scans/{scan_id}/runs")
def scans_runs(scan_id: str, conn=Depends(ro), _=Depends(auth)):
    return guard(service.scan_runs, conn, scan_id)


@app.get("/api/scans/{scan_id}/results/{run_date}")
def scans_results(scan_id: str, run_date: str, conn=Depends(ro), _=Depends(auth)):
    return guard(service.scan_results, conn, scan_id, run_date)


@app.get("/api/scans/{scan_id}/symbols")
def scans_symbols(scan_id: str, conn=Depends(ro), _=Depends(auth)):
    return guard(service.scan_symbols, conn, scan_id)


@app.get("/api/scans/{scan_id}/stats")
def scans_stats(scan_id: str, conn=Depends(ro), _=Depends(auth)):
    return guard(service.scan_stats, conn, scan_id)


@app.get("/api/symbols/{symbol}/ohlc")
def symbol_ohlc(symbol: str, timeframe: str = Query("daily"), conn=Depends(ro), _=Depends(auth)):
    return guard(service.ohlc, conn, symbol, timeframe)


@app.get("/api/symbols/{symbol}/scans")
def symbol_scans(symbol: str, conn=Depends(ro), _=Depends(auth)):
    return guard(service.symbol_scans, conn, symbol)


@app.get("/api/presets")
def presets_list(conn=Depends(ro), _=Depends(auth)):
    return guard(service.presets_list, conn)


@app.post("/api/presets/install")
def presets_install(payload: dict = Body(default={}), conn=Depends(rw), _=Depends(auth)):
    return guard(service.presets_install, conn, (payload or {}).get("names"))


@app.post("/api/alerts/test")
def alerts_test(_=Depends(auth)):
    return guard(service.alerts_test)


# static UI last, so /api/* routes win
WEB = Path(__file__).resolve().parent.parent / "web"
if WEB.exists():
    app.mount("/", StaticFiles(directory=str(WEB), html=True), name="web")
