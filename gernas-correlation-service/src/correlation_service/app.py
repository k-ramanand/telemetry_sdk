"""The HTTP service: routes, JSON, errors, sign-in, logging, OpenAPI and Swagger UI, as one WSGI application.

Runs locally (python -m correlation_service) and as an Azure Function App (function_app/function_app.py) unchanged.
"""
import base64
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from .core import Invalid, decide, new_row, validate_retrieve, validate_store
from .stores import Conflict, CosmosStore, MemoryStore, Unavailable

MAX_BODY = 16 * 1024
log = logging.getLogger("correlation_service")
OPENAPI = os.path.join(os.path.dirname(__file__), "openapi.json")
SWAGGER = os.environ.get("CS_SWAGGER_ASSETS", "https://cdnjs.cloudflare.com/ajax/libs/swagger-ui/5.17.14").rstrip("/")
DOCS = ("<!doctype html><html><head><title>Correlation Service</title><link rel='stylesheet' "
        f"href='{SWAGGER}/swagger-ui.min.css'></head><body><div id='ui'></div>"
        f"<script src='{SWAGGER}/swagger-ui-bundle.min.js'></script>"
        "<script>SwaggerUIBundle({url: 'openapi.json', dom_id: '#ui', persistAuthorization: true})</script></body></html>")


class Service:
    """Store and retrieve, over any store with the four methods; write conflicts are re-read and decided again."""

    def __init__(self, store):
        """Args: store — any store with rows, create, replace and ping (MemoryStore or CosmosStore)."""
        self.store, self._last, self._lock = store, "", threading.Lock()

    def _now(self):
        """The service clock, strictly increasing, so the latest hand-over is never ambiguous."""
        with self._lock:
            t = datetime.now(timezone.utc)
            text = t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            if text <= self._last:
                last = datetime.strptime(self._last, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
                text = (last + timedelta(microseconds=1)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            self._last = text
            return text

    def store_handover(self, payload):
        """POST /corr/store — adds the hand-over's open row; the same correlation id again changes nothing."""
        req = validate_store(payload)
        row = new_row(req, self._now())
        row["_id"] = req["correlationId"]
        created = self.store.create(row)
        return (201 if created else 200), dict(payload, success=True), {"correlationId": req["correlationId"], "created": created}

    def retrieve(self, payload):
        """POST /corr/retrieve — the rules of section 3.3; a claim or an added row is written with conflict detection."""
        req = validate_retrieve(payload)
        for _ in range(3):
            got, via, note = self._select(req)
            etags = {r["_id"]: e for r, e in got}
            if via == "aiFlowId" and len({r["businessTransactionId"] for r, _ in got}) > 1:   # a flow id must name one case
                resp, change = decide([], req)
                resp.update(reason="ambiguous", warning="aiFlowId matches hand-overs of several business transactions; give the businessTransactionId")
                return 200, resp, resp
            resp, change = decide([r for r, _ in got], req, via)
            if note and resp.get("Found"):
                resp["warning"] = note if not resp.get("warning") else resp["warning"] + "; " + note
            if change is None:
                return 200, resp, resp
            kind, row = change
            try:
                if kind == "claim":
                    self.store.replace(row, etags[row["_id"]])
                else:
                    row["_id"] = f"{row['correlationId']}:{row['resumeStep']}"
                    if not self.store.create(row):
                        raise Conflict(row["_id"])
                return 200, resp, resp
            except Conflict:
                continue                                        # someone else wrote first: read again, decide again
        raise Unavailable("conflicts persisted after 3 attempts")

    def _select(self, req):
        """Which rows to decide on: the hand-over named by correlationId (any transaction); else the business transaction's rows;
        else — no transaction id, or none stored for it — the AI flow's rows. Returns (rows, the key that found them, a warning or None)."""
        btx, flow, cid = req["businessTransactionId"], req["aiFlowId"], req["correlationId"]
        if cid is not None:
            got = self.store.handover_rows(cid)
            if got:
                stored = got[0][0]["businessTransactionId"]
                rows = self.store.rows(stored)                          # the whole transaction, so the rules see every hand-over
                note = None if btx in (None, stored) else f"businessTransactionId differs from the stored one ({stored}); found by correlationId"
                return rows, "businessTransactionId", note
        if btx is not None:
            got = self.store.rows(btx)
            if got or flow is None:
                return got, "businessTransactionId", None
        if flow is None:                                                # only an unknown correlation id: nothing to look at
            return [], "businessTransactionId", None
        got = self.store.rows(None, flow)
        if got and btx is not None:
            stored = sorted({r["businessTransactionId"] for r, _ in got})
            return got, "aiFlowId", f"no hand-over stored for businessTransactionId {btx}; found by aiFlowId (stored: {', '.join(stored)})"
        return got, "aiFlowId", None

    def transactions(self, btx):
        """GET /corr/transactions/{id} — the rows of one transaction, oldest first (for testing and support)."""
        rows = sorted((r for r, _ in self.store.rows(btx)), key=lambda r: (r["storedAt"], r["_id"]))
        return 200, [{k: v for k, v in r.items() if k != "_id"} for r in rows], {}


def settings():
    """Configuration from the environment; production refuses the in-memory store and switched-off sign-in."""
    s = {"env": os.environ.get("CS_ENV", "local"), "store": os.environ.get("CS_STORE", "memory"),
         "auth": os.environ.get("CS_AUTH_MODE", "none"), "role": os.environ.get("CS_ROLE", "Correlation.ReadWrite"),
         "endpoint": os.environ.get("CS_COSMOS_ENDPOINT"), "database": os.environ.get("CS_COSMOS_DATABASE", "gernas_correlation"),
         "container": os.environ.get("CS_COSMOS_CONTAINER", "correlation"), "key": os.environ.get("CS_COSMOS_KEY"),
         "ttl_days": os.environ.get("CS_TTL_DAYS", "90")}
    if s["env"] == "prod" and (s["store"] == "memory" or s["auth"] == "none"):
        raise SystemExit("CS_ENV=prod needs CS_STORE=cosmos and CS_AUTH_MODE=easyauth")
    return s


def make_store(s):
    """The store the settings ask for.

    Args: s — from settings().
    Returns: CosmosStore when CS_STORE=cosmos (managed identity unless CS_COSMOS_KEY is set), else MemoryStore.
    """
    if s["store"] == "cosmos":
        return CosmosStore(s["endpoint"], s["database"], s["container"], s["ttl_days"], s["key"])
    return MemoryStore()


MAX_REQUEST_ID = 128


def _request_id(given):
    """The id echoed in X-Request-Id and written to the log: the caller's, if it is short and printable, else a new UUID.

    Args: given — the caller's X-Request-Id header, or None.
    Returns: a string of at most MAX_REQUEST_ID printable ASCII characters (it can never split a header or flood the log).
    """
    if given and len(given) <= MAX_REQUEST_ID and given.isascii() and given.isprintable():
        return given
    return str(uuid.uuid4())


def _roles(environ):
    """The caller's app roles, from the header App Service Authentication adds; None when there is no header."""
    raw = environ.get("HTTP_X_MS_CLIENT_PRINCIPAL")
    if not raw:
        return None
    try:
        claims = json.loads(base64.b64decode(raw)).get("claims", [])
        return {c["val"] for c in claims if c.get("typ") in ("roles", "http://schemas.microsoft.com/ws/2008/06/identity/claims/role")}
    except (ValueError, TypeError, KeyError, AttributeError):
        return None                                               # an unreadable principal is treated as no sign-in (401)


def make_app(service=None, auth="none", role="Correlation.ReadWrite", ready=None):
    """A WSGI application around a Service."""

    def app(environ, start_response):
        started, method, path = time.time(), environ["REQUEST_METHOD"], environ.get("PATH_INFO", "/")
        request_id = _request_id(environ.get("HTTP_X_REQUEST_ID"))
        status, body, note, route = 500, {"error": "internal", "message": "unexpected error"}, {}, path
        try:
            if path in ("/healthz", "/readyz", "/openapi.json", "/docs") and method == "GET":
                route = path
                if path == "/healthz":
                    status, body = 200, {"status": "ok"}
                elif path == "/readyz":
                    ok = (ready or service.store.ping)()
                    status, body = (200, {"status": "ready"}) if ok else (503, {"error": "store_unavailable", "message": "store not reachable"})
                elif path == "/openapi.json":
                    with open(OPENAPI, encoding="utf-8") as f:
                        status, body = 200, json.load(f)
                else:
                    start_response("200 OK", [("Content-Type", "text/html; charset=utf-8"), ("X-Request-Id", request_id)])
                    return [DOCS.encode()]
            elif path.startswith("/corr/"):
                if auth == "easyauth":
                    roles = _roles(environ)
                    if roles is None:
                        raise PermissionError(401)
                    if role not in roles:
                        raise PermissionError(403)
                if method == "POST" and path in ("/corr/store", "/corr/retrieve"):
                    route = path
                    size = int(environ.get("CONTENT_LENGTH") or 0)
                    if size > MAX_BODY:
                        status, body = 413, {"error": "too_large", "message": f"body larger than {MAX_BODY} bytes"}
                    else:
                        try:
                            payload = json.loads(environ["wsgi.input"].read(size) or b"{}")
                        except ValueError:
                            raise Invalid("the body must be JSON")
                        if not isinstance(payload, dict):
                            raise Invalid("the body must be a JSON object")
                        status, body, note = (service.store_handover if path == "/corr/store" else service.retrieve)(payload)
                elif method == "GET" and path.startswith("/corr/transactions/") and len(path) > len("/corr/transactions/"):
                    route = "/corr/transactions/{businessTransactionId}"
                    status, body, note = service.transactions(path[len("/corr/transactions/"):])
                else:
                    status, body = 404, {"error": "not_found", "message": f"no route {method} {path}"}
            else:
                status, body = 404, {"error": "not_found", "message": f"no route {method} {path}"}
        except Invalid as e:
            status, body = 400, {"error": "invalid", "message": str(e)}
        except PermissionError as e:
            code = e.args[0]
            status, body = code, {"error": "unauthenticated" if code == 401 else "forbidden",
                                  "message": "sign-in required" if code == 401 else f"role {role} required"}
        except Unavailable as e:
            status, body = 503, {"error": "store_unavailable", "message": str(e)}
        except ValueError as e:                                   # the store is misconfigured (unsupported partition key)
            log.error("store configuration error: %s", e)
            status, body = 503, {"error": "store_unavailable", "message": "store is misconfigured; see the service log"}
        except Exception:                                         # never leak internals; the log has the trace
            log.exception("unhandled error")
        log.info(json.dumps({"time": datetime.now(timezone.utc).isoformat(), "requestId": request_id, "route": route,
                             "status": status, "latencyMs": int(1000 * (time.time() - started)),
                             "correlationId": note.get("correlationId"), "foundBy": note.get("foundBy"),
                             "reason": note.get("reason"), "firstContinuation": note.get("firstContinuation")}))
        data = json.dumps(body).encode()
        reasons = {200: "OK", 201: "Created", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden",
                   404: "Not Found", 413: "Payload Too Large", 500: "Internal Server Error", 503: "Service Unavailable"}
        start_response(f"{status} {reasons[status]}", [("Content-Type", "application/json"), ("X-Request-Id", request_id),
                                                       ("Content-Length", str(len(data)))])
        return [data]

    return app


def build():
    """The application as configured by the environment."""
    s = settings()
    return make_app(Service(make_store(s)), auth=s["auth"], role=s["role"])
