"""Scan definition (JSON condition tree) -> parameterised SQL.

Definition
----------
{
  "timeframe": "daily" | "weekly" | "monthly",          (default daily)
  "all": [ <node>, ... ]   or   "any": [ <node>, ... ], (top level, required)
  "sort": {"by": "rs_rating", "dir": "desc"},           (optional)
  "limit": 500,                                         (optional, per date)
  "include_incomplete": false                           (weekly/monthly: use the forming bar?)
}

Nodes
-----
group      {"all": [...]} | {"any": [...]} | {"not": <node>}
condition  {"left": <operand>, "op": <op>, "right": <operand>}
           ops: > >= < <= == != crosses_above crosses_below between
           between: "right" is [low, high]

Operands
--------
"close"                                   a column (daily + detector signals, or weekly/monthly column)
12.5                                      a number
{"field": "close", "lag": 1}              value N bars ago
{"agg": "max", "field": "high", "n": 20, "lag": 1}
                                          avg|max|min|sum over the N bars ending `lag` bars ago
                                          (lag 1 = "prior N bars", excludes today)
{"mul": [2, "vol_avg_20"]}                add | sub | mul | div (div by 0 -> NULL)
{"pct_diff": ["close", "sma_50"]}         (a / b - 1) * 100
{"abs": <operand>}

NULL semantics: any comparison involving a missing value is false, so symbols
without enough history never match. Column names are validated against the
live schema and numbers are inlined only after validation - no user text
reaches the SQL string.
"""
import math
from dataclasses import dataclass, field

TIMEFRAMES = ("daily", "weekly", "monthly")
OPS = {">": ">", ">=": ">=", "<": "<", "<=": "<=", "==": "=", "!=": "<>"}
CROSS = ("crosses_above", "crosses_below")
AGGS = {"avg": "AVG", "max": "MAX", "min": "MIN", "sum": "SUM"}
ARITH = {"add": "+", "sub": "-", "mul": "*", "div": "/"}
MAX_LAG = 300
MAX_WINDOW = 300
MAX_DEPTH = 12
MAX_NODES = 60

SNAPSHOT = {
    "daily": ["close", "chg_1d", "volume", "vol_ratio_20", "rs_rating",
              "adr_pct_20", "pct_from_high_52w"],
    "weekly": ["close", "ret_13w", "vol_ratio_10", "rsi_14"],
    "monthly": ["close", "ret_3m", "rsi_14"],
}


class ScanError(ValueError):
    """The scan definition is invalid (message is safe to show to the user)."""


@dataclass
class Compiled:
    sql: str
    timeframe: str
    table: str
    warm_bars: int
    include_incomplete: bool
    fields: list = field(default_factory=list)       # columns the scan references
    select_cols: list = field(default_factory=list)  # columns returned per hit
    uses_signals: bool = False


@dataclass
class Schema:
    """Which columns exist, per table. Build with schema_from_conn()."""
    tables: dict

    def resolve(self, timeframe, name):
        """-> 'main' | 'signals' | None"""
        if name in self.tables.get(timeframe, ()):
            return "main"
        if timeframe == "daily" and name in self.tables.get("signals", ()):
            return "signals"
        return None

    def available(self, timeframe):
        cols = set(self.tables.get(timeframe, ()))
        if timeframe == "daily":
            cols |= set(self.tables.get("signals", ()))
        return cols - {"date", "symbol"}


def schema_from_conn(conn) -> Schema:
    from core import db
    out = {}
    for t in ("daily", "weekly", "monthly", "signals"):
        if db.table_exists(conn, t):
            out[t] = set(db.columns(conn, t))
    return Schema(out)


class _Ctx:
    def __init__(self, schema, timeframe):
        self.schema, self.tf = schema, timeframe
        self.aliases = {}          # key -> (alias, sql)
        self.fields = []           # referenced columns, in order
        self.warm = 0
        self.nodes = 0
        self.uses_signals = False

    def column(self, name):
        if not isinstance(name, str):
            raise ScanError(f"field name must be text, got {name!r}")
        where = self.schema.resolve(self.tf, name)
        if where is None or name in ("date", "symbol"):
            raise ScanError(f"unknown field {name!r} for {self.tf} scans")
        if where == "signals":
            self.uses_signals = True
        if name not in self.fields:
            self.fields.append(name)
        return name

    def leaf(self, name, lag=0, n=None, agg=None):
        name = self.column(name)
        for label, v, cap in (("lag", lag, MAX_LAG), ("n", n or 1, MAX_WINDOW)):
            if not isinstance(v, int) or isinstance(v, bool) or v < 0 or v > cap:
                raise ScanError(f"{label} must be an integer between 0 and {cap}")
        if agg is None and lag == 0:
            return name
        key = (name, lag, n, agg)
        if key not in self.aliases:
            alias = f"x{len(self.aliases)}"
            if agg is None:
                sql = f"LAG({name}, {lag}) OVER (PARTITION BY symbol ORDER BY date)"
                self.warm = max(self.warm, lag)
            else:
                if n < 1:
                    raise ScanError("n must be >= 1")
                end = "CURRENT ROW" if lag == 0 else f"{lag} PRECEDING"
                frame = f"ROWS BETWEEN {n - 1 + lag} PRECEDING AND {end}"
                sql = (f"CASE WHEN rn >= {n + lag} THEN {AGGS[agg]}({name}) OVER "
                       f"(PARTITION BY symbol ORDER BY date {frame}) END")
                self.warm = max(self.warm, n + lag - 1)
            self.aliases[key] = (alias, sql)
        return self.aliases[key][0]


def _number(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ScanError(f"invalid number {v!r}")
    return repr(float(v))


def _operand(node, ctx: _Ctx, shift=0, depth=0):
    if depth > MAX_DEPTH:
        raise ScanError("expression nested too deeply")
    ctx.nodes += 1
    if ctx.nodes > MAX_NODES:
        raise ScanError("scan is too large")
    if isinstance(node, bool):
        raise ScanError("booleans are not valid operands (use 1 / 0)")
    if isinstance(node, (int, float)):
        return _number(node)
    if isinstance(node, str):
        return ctx.leaf(node, lag=shift)
    if not isinstance(node, dict) or len(node) == 0:
        raise ScanError(f"invalid operand {node!r}")

    if "agg" in node:
        extra = set(node) - {"agg", "field", "n", "lag"}
        if extra or node["agg"] not in AGGS or "n" not in node or "field" not in node:
            raise ScanError("agg needs: agg (avg|max|min|sum), field, n, optional lag")
        return ctx.leaf(node["field"], lag=int(node.get("lag", 0)) + shift,
                        n=node["n"], agg=node["agg"])
    if "field" in node:
        extra = set(node) - {"field", "lag"}
        if extra:
            raise ScanError(f"unexpected keys {sorted(extra)} in field operand")
        return ctx.leaf(node["field"], lag=int(node.get("lag", 0)) + shift)
    if len(node) == 1:
        (key, val), = node.items()
        if key in ARITH:
            if not isinstance(val, list) or len(val) < 2:
                raise ScanError(f"{key} needs a list of at least 2 operands")
            if key in ("sub", "div") and len(val) != 2:
                raise ScanError(f"{key} takes exactly 2 operands")
            parts = [_operand(v, ctx, shift, depth + 1) for v in val]
            if key == "div":
                return f"({parts[0]} / NULLIF({parts[1]}, 0))"
            return "(" + f" {ARITH[key]} ".join(parts) + ")"
        if key == "pct_diff":
            if not isinstance(val, list) or len(val) != 2:
                raise ScanError("pct_diff needs exactly 2 operands")
            a, b = (_operand(v, ctx, shift, depth + 1) for v in val)
            return f"(({a} / NULLIF({b}, 0) - 1) * 100)"
        if key == "abs":
            return f"ABS({_operand(val, ctx, shift, depth + 1)})"
    raise ScanError(f"unknown operand {node!r}")


def _condition(node, ctx: _Ctx, depth=0):
    if depth > MAX_DEPTH:
        raise ScanError("conditions nested too deeply")
    if not isinstance(node, dict):
        raise ScanError(f"invalid condition {node!r}")
    if "all" in node or "any" in node:
        key = "all" if "all" in node else "any"
        items = node[key]
        if not isinstance(items, list) or not items:
            raise ScanError(f"'{key}' needs a non-empty list")
        glue = " AND " if key == "all" else " OR "
        return "(" + glue.join(_condition(i, ctx, depth + 1) for i in items) + ")"
    if "not" in node:
        return f"(NOT {_condition(node['not'], ctx, depth + 1)})"

    missing = {"left", "op", "right"} - set(node)
    if missing:
        raise ScanError(f"condition is missing {sorted(missing)}")
    op = node["op"]
    if op == "between":
        rng = node["right"]
        if not isinstance(rng, list) or len(rng) != 2:
            raise ScanError("between needs right: [low, high]")
        x = _operand(node["left"], ctx)
        lo, hi = _operand(rng[0], ctx), _operand(rng[1], ctx)
        return f"({x} BETWEEN {lo} AND {hi})"
    if op in CROSS:
        a, b = _operand(node["left"], ctx), _operand(node["right"], ctx)
        a1, b1 = _operand(node["left"], ctx, shift=1), _operand(node["right"], ctx, shift=1)
        now, was = (">", "<=") if op == "crosses_above" else ("<", ">=")
        return f"(({a} {now} {b}) AND ({a1} {was} {b1}))"
    if op in OPS:
        return f"({_operand(node['left'], ctx)} {OPS[op]} {_operand(node['right'], ctx)})"
    raise ScanError(f"unknown operator {op!r}")


def compile_scan(defn: dict, schema: Schema) -> Compiled:
    if not isinstance(defn, dict):
        raise ScanError("definition must be a JSON object")
    tf = defn.get("timeframe", "daily")
    if tf not in TIMEFRAMES:
        raise ScanError(f"timeframe must be one of {TIMEFRAMES}")
    if tf not in schema.tables:
        raise ScanError(f"table '{tf}' does not exist yet - run the worker first")
    if ("all" in defn) == ("any" in defn):
        raise ScanError("top level needs exactly one of 'all' or 'any'")
    unknown = set(defn) - {"timeframe", "all", "any", "sort", "limit", "include_incomplete", "name", "description"}
    if unknown:
        raise ScanError(f"unknown top-level keys {sorted(unknown)}")

    ctx = _Ctx(schema, tf)
    cond = _condition({k: defn[k] for k in ("all", "any") if k in defn}, ctx)

    sort = defn.get("sort") or {}
    sort_by = sort.get("by")
    direction = str(sort.get("dir", "desc")).lower()
    if direction not in ("asc", "desc"):
        raise ScanError("sort.dir must be asc or desc")
    order = "symbol"
    if sort_by:
        order = f"{ctx.column(sort_by)} {direction.upper()} NULLS LAST, symbol"

    limit = defn.get("limit", 500)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 5000:
        raise ScanError("limit must be an integer between 1 and 5000")
    incomplete = bool(defn.get("include_incomplete", False))

    cols = ["symbol", "date"]
    for c in SNAPSHOT[tf] + ctx.fields:
        if schema.resolve(tf, c) and c not in cols:
            cols.append(c)
            if schema.resolve(tf, c) == "signals":
                ctx.uses_signals = True
    if sort_by and sort_by not in cols:
        cols.append(sort_by)

    sig_cols = [c for c in cols if schema.resolve(tf, c) == "signals"]
    if "signals" in schema.tables and sig_cols:
        sig_select = ", " + ", ".join(f"s.{c}" for c in sig_cols)
        join = "LEFT JOIN signals s ON s.symbol = t.symbol AND s.date = t.date"
    else:
        sig_select = join = ""
    complete = "" if (incomplete or tf == "daily") else "AND t.is_complete = 1"
    alias_sql = "".join(f",\n         {sql} AS {alias}" for alias, sql in ctx.aliases.values())
    final_cols = ", ".join(cols)

    sql = f"""WITH base AS (
  SELECT t.*{sig_select},
         ROW_NUMBER() OVER (PARTITION BY t.symbol ORDER BY t.date) AS rn
  FROM {tf} t {join}
  WHERE t.date >= :warm_from AND t.date <= :date_to {complete}
), feat AS (
  SELECT base.*{alias_sql}
  FROM base
), hit AS (
  SELECT {final_cols},
         ROW_NUMBER() OVER (PARTITION BY date ORDER BY {order}) AS _rk
  FROM feat
  WHERE date >= :date_from AND {cond}
)
SELECT {final_cols} FROM hit WHERE _rk <= {limit} ORDER BY date, _rk"""
    return Compiled(sql=sql, timeframe=tf, table=tf, warm_bars=ctx.warm + 1,
                    include_incomplete=incomplete, fields=ctx.fields,
                    select_cols=cols, uses_signals=ctx.uses_signals)


# ---------------------------------------------------------------- execution
def available_dates(conn, compiled: Compiled) -> list:
    extra = "" if (compiled.include_incomplete or compiled.timeframe == "daily") \
        else "WHERE is_complete = 1"
    return [r[0] for r in conn.execute(
        f"SELECT DISTINCT date FROM {compiled.table} {extra} ORDER BY date")]


def execute(conn, compiled: Compiled, date_from: str, date_to: str, dates=None):
    """Run the scan for date_from..date_to (inclusive). Returns list of dict rows."""
    dates = dates if dates is not None else available_dates(conn, compiled)
    if not dates:
        return []
    import bisect
    i = bisect.bisect_left(dates, date_from)
    warm_from = dates[max(0, i - compiled.warm_bars)]
    cur = conn.execute(compiled.sql, {"warm_from": warm_from, "date_from": date_from,
                                      "date_to": date_to})
    names = [d[0] for d in cur.description]
    return [dict(zip(names, row)) for row in cur.fetchall()]
