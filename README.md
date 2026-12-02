# nse-screener

Self-hosted, end-of-day technical screener for NSE stocks (Minervini / Qullamaggie / Stockbee
style), fed by [NSEDATA4ME](https://github.com/ancap97/NSEDATA4ME). Chartink-style scans you can
save, with alerts, per-scan history, and forward-return stats. Pure technical: no fundamentals,
no market monitor, no intraday.

```
NSEDATA4ME ─► worker ─► SQLite ─► detectors ─► scans ─► alerts (Telegram / ntfy)
 (Parquet)   indicators   daily      signals    saved scans        │
                          weekly                 + history         ▼
                          monthly         api (FastAPI) ◄──── web UI (charts, builder)
```

## Modules - each runs and tests on its own

They share nothing except the SQLite file, so you can bring them up one at a time.

| # | Module | Run it | Reads → writes | If it breaks, what still works |
|---|---|---|---|---|
| 1 | `worker` | `python -m worker.run_nightly` | NSEDATA4ME → `daily` `weekly` `monthly` `symbols` | nothing downstream gets new data, but everything keeps serving the last snapshot |
| 2 | `detectors` | `python -m detectors.run` | `daily` → `signals` (VCP, pivot, tightness, streaks) | all scans that don't use pattern fields |
| 3 | `scans` | `python -m scans.run` · `python -m scans.cli …` | `daily/weekly/monthly/signals` → `saved_scans` `scan_runs` `scan_results` | one broken scan never stops the others |
| 4 | `alerts` | `python -m alerts.send [--dry-run \| --test]` | scan results → Telegram / ntfy | scans and UI are unaffected |
| 5 | `api` | `uvicorn api.main:app` | SQLite (read-only) → JSON, serves `web/` | the pipeline runs without it |
| 6 | `web` | opened by the API at `/` | the API | – |
| 7 | `ops` | `python -m ops.pipeline` · `ops.scheduler` · `ops.backup` · **`ops.selfcheck`** | orchestrates 1-4 as separate processes | – |

### Test everything with one command

```bash
python -m ops.selfcheck
```
Runs each module on synthetic data in a throw-away DB, prints PASS/FAIL per module, and marks
modules that depend on a failed one as SKIPPED - so the first ❌ is the one to fix. More tests:
`python -m tests.run_all` (unit tests for worker + all other modules, then the self-check; the UI test needs Node).

## Setup (without Docker)

```bash
git clone https://github.com/ancap97/NSEDATA4ME.git        # data repo
python -m venv .venv && source .venv/bin/activate
pip install -r NSEDATA4ME/requirements.txt -r requirements.txt
cp .env.example .env && nano .env        # loaded automatically from the project folder (Windows too)

python -m ops.selfcheck                  # 1. confirm the code works on this machine (uses a throw-away DB)
python -m worker.run_nightly             # 2. first run downloads ~430 MB + builds the DB (slow)
python -m detectors.run                  # 3.
python -m scans.cli presets install      # 4. 15 starter scans - NOT automatic; `saved_scans` stays empty until you do this
python -m scans.run                      #    backfills each scan's history
python -m alerts.send --test             # 5. needs TELEGRAM_* or NTFY_URL
uvicorn api.main:app --host 127.0.0.1 --port 8000      # 6. open http://127.0.0.1:8000
```

`python -m ops.doctor` shows which database file is in use, whether `.env` was loaded, and how many scans it holds. Variables already set in your shell override `.env`.

**Schedule** (IST, weekdays): `30 18 * * 1-5  cd /opt/nse-screener && . .venv/bin/activate && set -a && . ./.env && set +a && python -m ops.pipeline >> data/pipeline.log 2>&1`
(put `CRON_TZ=Asia/Kolkata` above it). Re-running is safe: every stage skips if there is no new trading day.

**Docker:** `cp .env.example .env`, clone NSEDATA4ME beside `docker-compose.yml`, `docker compose up -d --build`.
The scheduler container runs the pipeline at `SCHEDULE_TIMES`; the API binds to 127.0.0.1:8000 -
reach it over Tailscale/WireGuard rather than opening the port. Use a Linux host: SQLite WAL
shared between containers is unreliable on Docker Desktop (Mac/Windows).

## Writing scans

Build them in the UI (builder, or the JSON box for anything fancier). Format:

```json
{"timeframe": "daily",
 "all": [
   {"left": "close",  "op": ">",  "right": "sma_50"},
   {"left": "volume", "op": ">",  "right": {"mul": [2, "vol_avg_20"]}},
   {"left": "close",  "op": ">",  "right": {"agg": "max", "field": "high", "n": 20, "lag": 1}},
   {"left": "rsi_14", "op": "crosses_above", "right": 60},
   {"left": "rs_rating", "op": "between", "right": [80, 99]},
   {"any": [{"left": "ret_63d", "op": ">=", "right": 50}, {"left": "ret_21d", "op": ">=", "right": 25}]}
 ],
 "sort": {"by": "rs_rating", "dir": "desc"}, "limit": 200}
```
Operands: a column · a number · `{"field","lag"}` (value N bars ago) · `{"agg": avg|max|min|sum, "field", "n", "lag"}`
· `{"add|sub|mul|div": [...]}` · `{"pct_diff": [a, b]}` · `{"abs": x}`. Groups: `all`, `any`, `not`.
Weekly/monthly scans only evaluate *completed* bars unless `"include_incomplete": true`.
Missing data never matches. Column names are checked against the live schema and no user text reaches SQL.

- **History:** saving a scan backfills ~500 days instantly (same SQL, all dates). *Editing the definition clears and rebuilds it.*
- **Alerts:** per scan toggle; mode `new` (entrants since previous run) or `all`. Only each scan's latest run is considered; marked sent only if a channel accepted it, so failures retry next run.
- **Performance tab:** forward 1/5/10/20-day returns of past hits vs the whole universe on the same days - a sanity check on whether a scan has any edge.
- `python -m scans.cli test scan.json` runs a scan without saving; `compile` prints the SQL.
- **`python -m ops.explain RELIANCE [--date YYYY-MM-DD]`** prints every Minervini trend-template and VCP check for one stock with the actual values, thresholds and PASS/FAIL - the quickest way to see why something did or didn't make a scan, or to compare the screener with your own eye.

Starter presets (tune them - thresholds are generic): Minervini trend template / + VCP setup / VCP breakout / RS-line high ·
Qullamaggie momentum leaders / surfing 10-20 EMA / tight flag / 20-day breakout · Stockbee 4% breakout / episodic pivot / 20% in 5 days ·
52-week high + RS-line high · weekly 10-week high / stage 2 · monthly 12-month breakout.

## What is stored

`daily` (500 trading days, 57 indicator columns), `weekly` (260), `monthly` (60), `signals` (daily-keyed pattern columns),
`symbols`, plus your scans/history. Roughly 40 MB per 100 eligible stocks (~400 MB for ~1,000). Column list: `worker/indicators.py`
and `detectors/*.py` (`GET /api/fields` shows what the live DB has). Tunables: `core/config.py`, `detectors/params.py`.

**Backups:** `python -m ops.backup` saves your scans, history and industry tags (everything else is regenerated nightly); `ops.backup restore FILE` merges them back.

## Honest caveats - read before trusting it with real money

1. **NSEDATA4ME adapter is untested against the real repo.** `worker/data_source.py` follows its README; everything else was
   tested on synthetic data. On first run check: loader signatures, turnover units (`MIN_TURNOVER` assumes rupees; an empty universe aborts loudly),
   and spot-check SMA/RSI/ATR against TradingView.
2. **The VCP detector is an approximation** (three 20-bar segments with shrinking depth, tight last segment, volume dry-up, price near pivot).
   It is fully vectorised so it backfills history, but it will not match a trader's eye-drawn VCPs. Review hits on charts and tune `detectors/params.py`.
3. **`api/main.py` was verified with a stand-in for FastAPI** (FastAPI could not be installed where this was built); the service layer
   underneath is tested directly. `ops.selfcheck` uses the real `TestClient` automatically if `httpx` is installed - run it once after `pip install httpx`.
4. **The UI was exercised with a fake DOM in Node, not a real browser.** Charts load `lightweight-charts` from unpkg (needs internet in your browser; tables work without).
5. `rs_rating` ranks within the liquid universe you store, not all of NSE. Dividends are not price-adjusted (data source limitation). EQ series only.
6. Signals are screens, not advice - forward-return stats on past hits are descriptive, not predictive.
