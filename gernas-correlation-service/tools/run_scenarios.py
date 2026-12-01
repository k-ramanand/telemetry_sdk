"""Run every business scenario of the Correlation Service and record what happened.

Each scenario makes real calls (store, retrieve, transactions), checks the answers, and records the request, the response
and the database rows after every step. The result goes to a JSON file that tools/build_report.py turns into a Word report.

    python tools/run_scenarios.py                         # in-process, in-memory store (no server needed)
    python tools/run_scenarios.py --url http://localhost:8080   # against a running service (Swagger's server)
    python tools/run_scenarios.py --out results.json

Scenarios about sign-in, an unavailable store and parallel callers need the in-process mode and are skipped with --url.
Exit code 0 when every check passes, 1 otherwise.
"""
import argparse
import base64
import io
import json
import os
import sys
import threading
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from correlation_service.app import Service, make_app          # noqa: E402
from correlation_service.stores import MemoryStore, Unavailable  # noqa: E402

DB_COLS = ["correlationId", "resumeStep", "gate", "status", "decidedAt", "resumedByTraceId"]


class Transport:
    """Calls the service: in-process (WSGI) or over HTTP."""

    def __init__(self, url=None, app=None):
        """Args: url — base URL of a running service; app — a WSGI app (used when url is None)."""
        self.url, self.app = url, app

    def call(self, method, path, body=None, headers=None, raw=None):
        """One request. Returns (status, parsed JSON body)."""
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
        if self.url:
            req = urllib.request.Request(self.url.rstrip("/") + path, data=data or None, method=method,
                                         headers=dict({"Content-Type": "application/json"}, **(headers or {})))
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    return r.status, json.loads(r.read() or b"null")
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read() or b"null")
        environ = {"REQUEST_METHOD": method, "PATH_INFO": path, "CONTENT_LENGTH": str(len(data)), "wsgi.input": io.BytesIO(data),
                   "SERVER_NAME": "t", "SERVER_PORT": "80", "wsgi.url_scheme": "http"}
        for k, v in (headers or {}).items():
            environ["HTTP_" + k.upper().replace("-", "_")] = v
        out = {}

        def start(status, hdrs):
            out["status"] = int(status.split()[0])
        text = b"".join(self.app(environ, start))
        return out["status"], json.loads(text)


class Scenario:
    """Collects the steps and checks of one scenario."""

    def __init__(self, sid, title, why, how, rule, tx):
        """Args: sid, title — name; why — the situation; how — how the service handles it; rule — rule number; tx — Transport."""
        self.d = {"id": sid, "title": title, "why": why, "how": how, "rule": rule, "steps": [], "checks": [], "db_final": []}
        self.tx = tx

    def step(self, label, method, path, body=None, headers=None, raw=None, btx=None):
        """Make one call, record it with the database rows afterwards (when btx is given). Returns (status, body)."""
        status, resp = self.tx.call(method, path, body, headers, raw)
        rec = {"label": label, "method": method, "path": path, "request": body, "status": status, "response": resp}
        if btx:
            rec["db_after"] = self.rows(btx)
        self.d["steps"].append(rec)
        return status, resp

    def store(self, label, btx, cid, gate, trace, span, **extra):
        """POST /corr/store."""
        body = dict(businessTransactionId=btx, correlationId=cid, gate=gate, predecessorTraceId=trace, predecessorSpanId=span, **extra)
        return self.step(label, "POST", "/corr/store", body, btx=btx)

    def retrieve(self, label, btx, curr, gate=None, decided=None, step="main", **extra):
        """POST /corr/retrieve."""
        body = dict(businessTransactionId=btx, currTraceId=curr, gate=gate, decidedAt=decided, resumeStep=step, **extra)
        return self.step(label, "POST", "/corr/retrieve", body, btx=btx)

    def rows(self, btx):
        """The database rows of one transaction (GET /corr/transactions/{id}), key columns only."""
        status, rows = self.tx.call("GET", "/corr/transactions/" + btx)
        return [{c: r.get(c) for c in DB_COLS} for r in rows] if status == 200 else []

    def check(self, what, ok, got=None):
        """Record a check; got is shown when it fails."""
        self.d["checks"].append({"what": what, "ok": bool(ok), "got": None if ok else got})

    def finish(self, btx=None):
        """Close the scenario: the final rows and the verdict."""
        if btx:
            self.d["db_final"] = self.rows(btx)
        self.d["passed"] = all(c["ok"] for c in self.d["checks"])
        return self.d


def scenarios(tx, in_process):
    """All scenarios, in order. Yields finished scenario dicts."""
    S = lambda *a: Scenario(*a, tx)           # noqa: E731

    s = S("S1", "First execution — nothing stored", "A flow runs for the first time. No earlier trace exists.",
          "Retrieve finds no rows and answers Found=false. The caller starts a new trace with no link. Nothing is written.", "6", )
    b = "btx-s1"
    _, r = s.retrieve("Retrieve before any store", b, "T1")
    s.check("Found is false", r["Found"] is False, r)
    s.check("no predecessor returned", r["predecessorTraceId"] is None)
    s.check("database still empty", s.rows(b) == [])
    yield s.finish(b)

    s = S("S2", "Normal hand-over across a human approval", "Trace A stops at a gate. A person decides. Trace B starts afterwards.",
          "Store writes an open row before the task is created. Retrieve finds it by transaction + gate, claims it (open -> resumed) "
          "and returns Trace A's id and span.", "2/3")
    b = "btx-s2"
    st, r = s.store("Trace A stores the hand-over", b, "C1", "G1", "TA", "SA", aiFlowId="flow-1")
    s.check("store answers 201 and success", st == 201 and r["success"] is True, (st, r))
    s.check("one open row written", [x["status"] for x in s.rows(b)] == ["open"])
    st, r = s.retrieve("Trace B retrieves after the decision", b, "TB", gate="G1", decided="2026-01-01T10:00:00Z")
    s.check("Found with Trace A's ids", r["Found"] and r["predecessorTraceId"] == "TA" and r["predecessorSpanId"] == "SA", r)
    s.check("firstContinuation is true", r["firstContinuation"] is True)
    s.check("foundBy is businessTransactionId+gate", r["foundBy"] == "businessTransactionId+gate", r["foundBy"])
    row = s.rows(b)[0]
    s.check("row is now resumed by TB with the decision time", row["status"] == "resumed" and row["resumedByTraceId"] == "TB"
            and row["decidedAt"] == "2026-01-01T10:00:00Z", row)
    yield s.finish(b)

    s = S("S3", "Retrieve without a gate (one open hand-over)", "The caller does not know the gate.",
          "Exactly one hand-over is open, so it is chosen. foundBy shows only businessTransactionId.", "3")
    b = "btx-s3"
    s.store("Store", b, "C1", "G1", "TA", "SA")
    _, r = s.retrieve("Retrieve with no gate and no decision time", b, "TB")
    s.check("Found, one open hand-over chosen", r["Found"] and r["correlationId"] == "C1", r)
    s.check("foundBy is businessTransactionId", r["foundBy"] == "businessTransactionId", r["foundBy"])
    yield s.finish(b)

    s = S("S4", "Exact match by correlation id", "The gate returned the hand-over id, so the caller is sure which one it wants.",
          "An exact id wins over every other rule.", "1")
    b = "btx-s4"
    s.store("Store G1", b, "C1", "G1", "TA", "SA")
    s.store("Store G2 (a second open hand-over)", b, "C2", "G2", "TA2", "SA2")
    _, r = s.retrieve("Retrieve asking for C2", b, "TB", correlationId="C2")
    s.check("C2 returned", r["Found"] and r["correlationId"] == "C2" and r["predecessorTraceId"] == "TA2", r)
    s.check("foundBy is correlationId", r["foundBy"] == "correlationId", r["foundBy"])
    yield s.finish(b)

    s = S("S5", "Exact match by task reference", "The gate system's own task id is known.",
          "taskRef is the second exact id (after correlationId).", "1")
    b = "btx-s5"
    s.store("Store with task reference", b, "C1", "G1", "TA", "SA", taskRef="TASK-77")
    s.store("Store another, no task reference", b, "C2", "G1", "TA2", "SA2")
    _, r = s.retrieve("Retrieve by taskRef", b, "TB", taskRef="TASK-77")
    s.check("C1 returned by taskRef", r["Found"] and r["correlationId"] == "C1" and r["foundBy"] == "taskRef", r)
    yield s.finish(b)

    s = S("S6", "Duplicate store request", "The caller retries a store (timeout, double click).",
          "The same correlationId is never written twice: 200, created=false, the stored row is untouched.", "-")
    b = "btx-s6"
    s.store("First store", b, "C1", "G1", "TA", "SA")
    before = s.rows(b)
    st, r = s.store("Same store again, with different trace ids", b, "C1", "G1", "OTHER", "OTHER")
    s.check("second store answers 200", st == 200 and r["success"] is True, (st, r))
    s.check("rows unchanged (still one, original)", s.rows(b) == before and len(before) == 1)
    _, g = s.retrieve("Retrieve returns the ORIGINAL trace id", b, "TB")
    s.check("original predecessor kept", g["predecessorTraceId"] == "TA", g)
    yield s.finish(b)

    s = S("S7", "Duplicate decision (same decision time sent twice)", "The approval event is delivered twice.",
          "The decision time matches a row, so it is recognised as a repeat: firstContinuation=false, nothing changes. "
          "The caller must not continue the work twice.", "2")
    b = "btx-s7"
    s.store("Store", b, "C1", "G1", "TA", "SA")
    _, r1 = s.retrieve("First delivery", b, "TB", gate="G1", decided="D1")
    _, r2 = s.retrieve("Second delivery of the same decision", b, "TB2", gate="G1", decided="D1")
    s.check("first delivery is the first continuation", r1["firstContinuation"] is True)
    s.check("second delivery is NOT", r2["firstContinuation"] is False and r2["Found"], r2)
    s.check("both give the same predecessor", r1["predecessorTraceId"] == r2["predecessorTraceId"] == "TA")
    s.check("still one row, resumed by the first trace", [(x["status"], x["resumedByTraceId"]) for x in s.rows(b)] == [("resumed", "TB")])
    yield s.finish(b)

    s = S("S8", "Retry of the same resume step", "Trace B's SDK retries retrieve after a timeout (no decision time sent).",
          "The resume step already has a row, so the answer is a repeat (firstContinuation=false) and nothing is written.", "5")
    b = "btx-s8"
    s.store("Store", b, "C1", "G1", "TA", "SA")
    _, r1 = s.retrieve("Retrieve", b, "TB")
    _, r2 = s.retrieve("Retry", b, "TB")
    s.check("first is true, retry is false", r1["firstContinuation"] is True and r2["firstContinuation"] is False, (r1, r2))
    s.check("one row only", len(s.rows(b)) == 1)
    yield s.finish(b)

    s = S("S9", "Parallel paths after one decision", "One approval starts two branches that each need the link.",
          "Each resume step claims its own row. The first claims the stored row; the next adds a row "
          "(id <correlationId>:<step>) with the same predecessor, so each branch gets its own link.", "2")
    b = "btx-s9"
    s.store("Store", b, "C1", "G1", "TA", "SA")
    _, r1 = s.retrieve("Branch 'main'", b, "TB", gate="G1", decided="D1", step="main")
    _, r2 = s.retrieve("Branch 'audit'", b, "TC", gate="G1", decided="D1", step="audit")
    s.check("both branches are first continuations", r1["firstContinuation"] and r2["firstContinuation"], (r1, r2))
    s.check("both link to Trace A", r1["predecessorTraceId"] == r2["predecessorTraceId"] == "TA")
    s.check("second found by decidedAt", r2["foundBy"] == "decidedAt", r2["foundBy"])
    rows = s.rows(b)
    s.check("two rows: main and audit, both resumed", sorted((x["resumeStep"], x["status"]) for x in rows)
            == [("audit", "resumed"), ("main", "resumed")], rows)
    yield s.finish(b)

    s = S("S10", "Two open gates and no gate given", "Two approvals are waiting in the same transaction; the caller does not say which.",
          "The service does not guess. It answers Found=false, reason=ambiguous and changes nothing. With the gate it resolves.", "4")
    b = "btx-s10"
    s.store("Store G1", b, "C1", "G1", "TA", "SA")
    s.store("Store G2", b, "C2", "G2", "TA2", "SA2")
    _, r = s.retrieve("Retrieve without gate", b, "TB")
    s.check("ambiguous, no link", r["Found"] is False and r["reason"] == "ambiguous", r)
    s.check("both rows still open", [x["status"] for x in s.rows(b)] == ["open", "open"])
    _, r = s.retrieve("Retrieve again, now with gate G2", b, "TB", gate="G2")
    s.check("G2's hand-over returned", r["Found"] and r["correlationId"] == "C2", r)
    yield s.finish(b)

    s = S("S11", "A new decision whose hand-over is not stored yet", "A second approval arrives before its store call has landed.",
          "No row is open and the stored decision time differs, so the service refuses to reuse the old hand-over: "
          "Found=false, reason=not_stored. The caller can wait and retry.", "5")
    b = "btx-s11"
    s.store("Store", b, "C1", "G1", "TA", "SA")
    s.retrieve("Decision D1 resumes it", b, "TB", gate="G1", decided="D1")
    _, r = s.retrieve("Decision D2 arrives, nothing stored for it", b, "TC", gate="G1", decided="D2")
    s.check("not_stored, no link", r["Found"] is False and r["reason"] == "not_stored", r)
    s.check("no row added", len(s.rows(b)) == 1)
    s.store("The second hand-over is stored late", b, "C2", "G1", "TB", "SB")
    _, r = s.retrieve("Retry decision D2", b, "TC", gate="G1", decided="D2")
    s.check("now found, linked to Trace B", r["Found"] and r["correlationId"] == "C2" and r["predecessorTraceId"] == "TB", r)
    yield s.finish(b)

    s = S("S12", "Unknown correlation id supplied", "The caller sends an id the service has never seen.",
          "A warning is returned and the normal rules still run, so a good link is not lost to a bad id.", "1 then 3")
    b = "btx-s12"
    s.store("Store", b, "C1", "G1", "TA", "SA")
    _, r = s.retrieve("Retrieve with correlationId NOPE", b, "TB", correlationId="NOPE")
    s.check("warning says correlationId not found", r["warning"] == "correlationId not found", r["warning"])
    s.check("still found by the open hand-over", r["Found"] and r["correlationId"] == "C1", r)
    yield s.finish(b)

    s = S("S13", "Loop: later hand-overs in the same transaction", "A journey passes several gates (G1, then G2).",
          "Each gate has its own hand-over. Retrieve with the gate picks the right one; the earlier one stays resumed.", "3")
    b = "btx-s13"
    s.store("Store G1", b, "C1", "G1", "T1", "S1")
    s.retrieve("Resume after G1", b, "T2", gate="G1", decided="D1")
    s.store("Store G2 (from Trace T2)", b, "C2", "G2", "T2", "S2")
    _, r = s.retrieve("Resume after G2", b, "T3", gate="G2", decided="D2")
    s.check("T3 links to T2, not T1", r["Found"] and r["predecessorTraceId"] == "T2" and r["correlationId"] == "C2", r)
    s.check("chain T1 -> T2 -> T3 in the rows", [(x["gate"], x["resumedByTraceId"]) for x in s.rows(b)] == [("G1", "T2"), ("G2", "T3")])
    yield s.finish(b)

    s = S("S14", "Bad requests", "The caller sends something wrong.",
          "400 with the field named. No row is written. The body is never logged.", "-")
    b = "btx-s14"
    st, r = s.step("Retrieve without currTraceId", "POST", "/corr/retrieve", {"businessTransactionId": b})
    s.check("400 'currTraceId is required'", st == 400 and "currTraceId is required" in r["message"], (st, r))
    st, r = s.step("Store without gate", "POST", "/corr/store", {"businessTransactionId": b, "correlationId": "C", "predecessorTraceId": "T", "predecessorSpanId": "S"})
    s.check("400 'gate is required'", st == 400 and "gate is required" in r["message"], (st, r))
    st, r = s.step("Body that is not JSON", "POST", "/corr/store", raw=b"{not json")
    s.check("400 'must be JSON'", st == 400, (st, r))
    st, r = s.step("Body that is a list", "POST", "/corr/store", raw=b"[1,2]")
    s.check("400 'must be a JSON object'", st == 400, (st, r))
    st, r = s.step("Body over 16 KB", "POST", "/corr/store", raw=b"x" * 20000)
    s.check("413 too_large", st == 413, (st, r))
    st, r = s.step("Unknown route", "GET", "/corr/nothing")
    s.check("404 not_found", st == 404, (st, r))
    s.check("nothing was written", s.rows(b) == [])
    yield s.finish(b)

    s = S("S15", "Health, readiness and documentation", "Platform probes and developers.",
          "/healthz is always 200; /readyz checks the store; /openapi.json and /docs serve the contract and Swagger.", "-")
    st, r = s.step("GET /healthz", "GET", "/healthz")
    s.check("healthz 200", st == 200 and r["status"] == "ok", (st, r))
    st, r = s.step("GET /readyz", "GET", "/readyz")
    s.check("readyz 200", st == 200, (st, r))
    st, r = s.step("GET /openapi.json (summary)", "GET", "/openapi.json")
    paths = sorted(r["paths"]) if st == 200 else []
    s.d["steps"][-1]["response"] = {"paths": paths}
    s.check("contract lists all 3 business paths", {"/corr/store", "/corr/retrieve", "/corr/transactions/{businessTransactionId}"} <= set(paths), paths)
    yield s.finish()

    s = S("S19", "Fallback lookups: aiFlowId and correlationId", "The caller has no transaction id, or sends one that is not in the database.",
          "A correlationId that is stored finds its hand-over first, in whatever transaction it is (a warning names the stored one if the "
          "request's transaction id differs). Otherwise the rows are read by businessTransactionId; if it is missing or has no rows, by "
          "aiFlowId, with a warning naming the stored transaction. One of the three ids is enough.", "0 (rows read)")
    b = "btx-s19"
    s.store("Store, with an AI flow id", b, "C19", "G1", "TA", "SA", aiFlowId="flow-s19")
    _, r = s.step("Retrieve with a transaction id that does not exist, plus the aiFlowId", "POST", "/corr/retrieve",
                  dict(businessTransactionId="btx-unknown", aiFlowId="flow-s19", currTraceId="TB", resumeStep="main"), btx=b)
    s.check("found through aiFlowId", r["Found"] and r["correlationId"] == "C19" and r["predecessorTraceId"] == "TA", r)
    s.check("foundBy says aiFlowId", r["foundBy"] == "aiFlowId", r["foundBy"])
    s.check("a warning names the stored transaction", "found by aiFlowId" in (r["warning"] or "") and b in r["warning"], r["warning"])
    s.check("first continuation, row claimed", r["firstContinuation"] is True and s.rows(b)[0]["status"] == "resumed")
    _, r = s.step("Retrieve with only the aiFlowId (other resume step)", "POST", "/corr/retrieve",
                  dict(aiFlowId="flow-s19", currTraceId="TC", resumeStep="audit"), btx=b)
    s.check("found with the aiFlowId alone", r["Found"] and r["predecessorTraceId"] == "TA" and r["firstContinuation"], r)
    _, r = s.step("Retrieve with only the correlationId", "POST", "/corr/retrieve",
                  dict(correlationId="C19", currTraceId="TD", resumeStep="third"), btx=b)
    s.check("found with the correlationId alone, foundBy correlationId", r["Found"] and r["foundBy"] == "correlationId", r)
    _, r = s.step("Retrieve with a wrong transaction id but the right correlationId", "POST", "/corr/retrieve",
                  dict(businessTransactionId="btx-wrong", correlationId="C19", currTraceId="TD", resumeStep="third"), btx=b)
    s.check("still found; repeat of the same step", r["Found"] and r["firstContinuation"] is False, r)
    s.check("a warning says the transaction id differs", "differs from the stored one" in (r["warning"] or ""), r["warning"])
    _, r = s.step("Retrieve with three unknown ids", "POST", "/corr/retrieve",
                  dict(businessTransactionId="x", aiFlowId="y", correlationId="z", currTraceId="TE"), btx=b)
    s.check("not found: a first execution (with a warning)", r["Found"] is False and r["warning"] == "correlationId not found", r)
    s.check("three resumed rows: main, audit, third", sorted(x["resumeStep"] for x in s.rows(b)) == ["audit", "main", "third"], s.rows(b))
    yield s.finish(b)

    s = S("S20", "One AI flow id shared by several cases", "An AI flow id is reused across business transactions, and the caller sends only the AI flow.",
          "An AI flow id is trusted only when it names one case. When its hand-overs belong to several transactions the answer is "
          "not found, reason ambiguous, with a warning asking for the businessTransactionId — never a link to a case picked by chance, "
          "even when only one of the cases still has an open hand-over.", "lookup 3")
    a_, b_ = "btx-s20-a", "btx-s20-b"
    s.store("Case A stores its hand-over at G1", a_, "C20A", "G1", "TA", "SA", aiFlowId="flow-s20")
    s.store("Case B stores its hand-over at G1", b_, "C20B", "G1", "TB", "SB", aiFlowId="flow-s20")
    _, r = s.step("Case B continues (with its transaction id)", "POST", "/corr/retrieve",
                  dict(businessTransactionId=b_, gate="G1", decidedAt="2026-11-17T06:12:30Z", currTraceId="TB2"), btx=b_)
    s.check("case B resumed by its own transaction id", r["Found"] and r["firstContinuation"] is True, r)
    _, r = s.step("A caller sends only the shared AI flow id (case A's hand-over is the only one open)", "POST", "/corr/retrieve",
                  dict(aiFlowId="flow-s20", gate="G1", decidedAt="2026-11-18T08:00:00Z", currTraceId="TX"), btx=a_)
    s.check("not found, reason ambiguous", r["Found"] is False and r["reason"] == "ambiguous", r)
    s.check("a warning asks for the businessTransactionId", "several business transactions" in (r["warning"] or ""), r["warning"])
    s.check("case A's hand-over is untouched (still open)", [x["status"] for x in s.rows(a_)] == ["open"], s.rows(a_))
    yield s.finish(a_)

    if not in_process:
        return

    # ---- in-process only ----
    principal = lambda roles: {"X-MS-CLIENT-PRINCIPAL": base64.b64encode(json.dumps(     # noqa: E731
        {"claims": [{"typ": "roles", "val": r} for r in roles]}).encode()).decode()}
    secured = Transport(app=make_app(Service(MemoryStore()), auth="easyauth"))
    s = S("S16", "Sign-in and role (Azure Easy Auth)", "In Azure the platform signs the caller in and passes X-MS-CLIENT-PRINCIPAL.",
          "No header or unreadable header: 401. Signed in without the role Correlation.ReadWrite: 403. With the role: allowed. "
          "Health probes stay open.", "-")
    s.tx = secured
    body = dict(businessTransactionId="btx-s16", correlationId="C1", gate="G1", predecessorTraceId="T", predecessorSpanId="S")
    st, _ = s.step("No sign-in header", "POST", "/corr/store", body)
    s.check("401 without header", st == 401, st)
    st, _ = s.step("Unreadable header", "POST", "/corr/store", body, headers={"X-MS-CLIENT-PRINCIPAL": "%%%"})
    s.check("401 with garbage header", st == 401, st)
    st, _ = s.step("Signed in, wrong role", "POST", "/corr/store", body, headers=principal(["Other.Role"]))
    s.check("403 wrong role", st == 403, st)
    st, _ = s.step("Signed in, right role", "POST", "/corr/store", body, headers=principal(["Correlation.ReadWrite"]))
    s.check("201 with role", st == 201, st)
    st, _ = s.step("/healthz without sign-in", "GET", "/healthz")
    s.check("healthz open", st == 200, st)
    yield s.finish()

    class Down(MemoryStore):
        """A store that cannot be reached."""

        def rows(self, *a, **k):
            """Always fails."""
            raise Unavailable("rows: 503")

        def ping(self):
            """Never ready."""
            return False
    down = Transport(app=make_app(Service(Down())))
    s = S("S17", "Database unavailable", "Cosmos DB cannot be reached.",
          "503 store_unavailable on the API, /readyz 503, /healthz still 200. The caller's SDK logs it and the loan carries on; "
          "only the link is missing.", "-")
    s.tx = down
    st, r = s.step("Retrieve while the store is down", "POST", "/corr/retrieve", {"businessTransactionId": "b", "currTraceId": "T"})
    s.check("503 store_unavailable", st == 503 and r["error"] == "store_unavailable", (st, r))
    st, _ = s.step("GET /readyz", "GET", "/readyz")
    s.check("readyz 503", st == 503, st)
    st, _ = s.step("GET /healthz", "GET", "/healthz")
    s.check("healthz still 200", st == 200, st)
    yield s.finish()

    par = Transport(app=make_app(Service(MemoryStore())))
    s = S("S18", "Many callers at the same moment", "40 copies of the same decision arrive in parallel (queue redelivery).",
          "Writes use the row's ETag. Exactly one caller wins the claim; the others re-read, see a repeat and get "
          "firstContinuation=false. Never two first continuations.", "-")
    s.tx = par
    b = "btx-s18"
    s.store("Store", b, "C1", "G1", "TA", "SA")
    results = []

    def worker(i):
        """One caller."""
        _, r = par.call("POST", "/corr/retrieve", dict(businessTransactionId=b, currTraceId=f"T{i}", gate="G1", decidedAt="D1", resumeStep="main"))
        results.append(r)
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(40)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    firsts = [r["firstContinuation"] for r in results]
    s.d["steps"].append({"label": "40 parallel retrieves, same decision", "method": "POST", "path": "/corr/retrieve",
                         "request": {"callers": 40, "decidedAt": "D1"}, "status": 200,
                         "response": {"firstContinuation=true": firsts.count(True), "firstContinuation=false": firsts.count(False)}})
    s.check("exactly one first continuation", firsts.count(True) == 1 and firsts.count(False) == 39, (firsts.count(True), firsts.count(False)))
    s.check("every caller got Trace A", all(r["predecessorTraceId"] == "TA" for r in results))
    s.check("one row in the database", len(s.rows(b)) == 1)
    yield s.finish(b)


def main():
    """Run, print a summary, write the JSON."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url", help="base URL of a running service; default is in-process")
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", "scenario_results.json"))
    a = ap.parse_args()
    tx = Transport(url=a.url) if a.url else Transport(app=make_app(Service(MemoryStore())))
    results = sorted(scenarios(tx, in_process=not a.url), key=lambda r: int(r["id"][1:]))
    ok = True
    for r in results:
        bad = [c for c in r["checks"] if not c["ok"]]
        ok &= not bad
        print(f"{'PASS' if not bad else 'FAIL'}  {r['id']:<4} {r['title']}  ({len(r['checks'])} checks)")
        for c in bad:
            print(f"        FAILED: {c['what']}  got: {c['got']}")
    json.dump({"target": a.url or "in-process, in-memory store", "scenarios": results}, open(a.out, "w", encoding="utf-8"), indent=1)
    print(f"\n{sum(r['passed'] for r in results)}/{len(results)} scenarios pass; results in {a.out}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
