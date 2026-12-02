"""Minimal stand-in for FastAPI, used only when the real package is not installed.

It records routes and lets tests call the handler functions with dependency
injection, so api/main.py is still imported, wired and executed. It does NOT
replace FastAPI's own validation; when real FastAPI + httpx are installed the
self-check uses TestClient instead.
"""
import inspect
import re
import sys
import types


class HTTPException(Exception):
    def __init__(self, status_code, detail=None):
        self.status_code, self.detail = status_code, detail


class _Marker:
    def __init__(self, kind, default=None, dep=None):
        self.kind, self.default, self.dep = kind, default, dep


def Depends(dep): return _Marker("dep", dep=dep)
def Header(default=None): return _Marker("header", default)
def Query(default=None): return _Marker("query", default)
def Body(default=...): return _Marker("body", default)


class FastAPI:
    def __init__(self, **kw): self.routes, self.mounts = [], []

    def _reg(self, method):
        def deco_factory(path):
            def deco(fn):
                rx = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", path) + "$")
                self.routes.append((method, rx, fn)); return fn
            return deco
        return deco_factory

    get = property(lambda s: s._reg("GET")); post = property(lambda s: s._reg("POST"))
    put = property(lambda s: s._reg("PUT")); delete = property(lambda s: s._reg("DELETE"))
    def mount(self, path, app, name=None): self.mounts.append((path, app))


class StaticFiles:
    def __init__(self, directory, html=False): self.directory = directory


def kind_of(default):
    """Classify a parameter default as shim marker OR a real fastapi.params object.
    -> (kind, default_value, dependency) or None for an ordinary parameter."""
    if isinstance(default, _Marker):
        return default.kind, default.default, default.dep
    dep = getattr(default, "dependency", None)
    if dep is not None and type(default).__name__ == "Depends":
        return "dep", None, dep
    name = type(default).__name__
    if name in ("Header", "Query", "Body"):
        d = getattr(default, "default", None)
        if d is Ellipsis or type(d).__name__ == "PydanticUndefinedType":
            d = ...
        return name.lower(), d, None
    return None


def _resolve(fn, path_params, query, body, headers, cleanups):
    kwargs = {}
    for name, p in inspect.signature(fn).parameters.items():
        k = kind_of(p.default)
        if k:
            kind, d, dep = k
            if kind == "dep":
                kwargs[name] = _call_dep(dep, query, body, headers, cleanups)
            elif kind == "header":
                kwargs[name] = headers.get(name.replace("_", "-").lower(), d)
            elif kind == "query":
                kwargs[name] = query.get(name, d)
            elif kind == "body":
                if body is None and d is ...:
                    raise HTTPException(422, "body required")
                kwargs[name] = body if body is not None else d
        elif name in path_params:
            kwargs[name] = path_params[name]
    return kwargs


def _call_dep(dep, query, body, headers, cleanups):
    out = dep(**_resolve(dep, {}, query, body, headers, cleanups))
    if inspect.isgenerator(out):
        cleanups.append(out)
        return next(out)
    return out


def call_routes(routes, method, path, query=None, body=None, headers=None):
    """routes: [(METHOD, compiled_regex, endpoint)] -> (status, data)"""
    headers = {k.lower(): v for k, v in (headers or {}).items()}
    for m, rx, fn in routes:
        match = rx.match(path)
        if m == method and match:
            cleanups = []
            try:
                return 200, fn(**_resolve(fn, match.groupdict(), query or {}, body, headers, cleanups))
            except Exception as exc:                       # HTTPException from shim or real FastAPI
                if hasattr(exc, "status_code"):
                    return exc.status_code, {"detail": exc.detail}
                raise
            finally:
                for g in cleanups:
                    try: next(g)
                    except StopIteration: pass
    return 404, {"detail": "no route"}


def call(app, method, path, query=None, body=None, headers=None):
    return call_routes(app.routes, method, path, query, body, headers)


def real_routes(app):
    """Route table of a real FastAPI app (skips the static mount)."""
    out = []
    for r in app.routes:
        if hasattr(r, "endpoint") and hasattr(r, "path_regex"):
            for m in r.methods or ():
                out.append((m, r.path_regex, r.endpoint))
    return out


def install():
    fa = types.ModuleType("fastapi")
    fa.FastAPI, fa.HTTPException, fa.Depends = FastAPI, HTTPException, Depends
    fa.Header, fa.Query, fa.Body = Header, Query, Body
    st = types.ModuleType("fastapi.staticfiles"); st.StaticFiles = StaticFiles
    fa.staticfiles = st
    sys.modules["fastapi"], sys.modules["fastapi.staticfiles"] = fa, st
