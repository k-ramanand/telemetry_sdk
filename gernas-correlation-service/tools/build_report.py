"""Build the Word report (docs/GERNAS_Correlation_API_Test_Report.docx) from docs/scenario_results.json.

    python tools/run_scenarios.py && python tools/build_report.py

Needs python-docx and matplotlib (documentation tooling only; the service itself needs neither).
"""
import json
import os
import re
import subprocess
import sys
from datetime import date

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt                                    # noqa: E402
from matplotlib.patches import FancyBboxPatch                       # noqa: E402
from docx import Document                                           # noqa: E402
from docx.enum.section import WD_ORIENT                             # noqa: E402
from docx.enum.text import WD_ALIGN_PARAGRAPH                       # noqa: E402
from docx.oxml import OxmlElement                                   # noqa: E402
from docx.oxml.ns import qn                                         # noqa: E402
from docx.shared import Inches, Pt, RGBColor                        # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run_tests():
    """Run the unit and acceptance tests now, so the report states the real count, not a number typed in."""
    out = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "."], cwd=os.path.join(ROOT, "tests"),
                         capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=os.path.join(ROOT, "src")))
    ran = int(re.search(r"Ran (\d+) tests", out.stderr).group(1)); skipped = re.search(r"skipped=(\d+)", out.stderr)
    skipped = int(skipped.group(1)) if skipped else 0; ok = out.returncode == 0
    text = (f"{ran} tests, {'all pass' if ok else 'SOME FAIL'}" + (f" ({skipped} skipped: it needs the azure-functions package)" if skipped else "") + ".")
    return text, ran


TESTS, TESTS_N = _run_tests()
DOCS = os.path.join(ROOT, "docs")
IMG = os.path.join(DOCS, "img")
NAVY, BLUE, GREY, GREEN, RED = "1F3A5F", "2E6DA4", "F2F5F9", "2E7D32", "C62828"


# ------------------------------------------------------------------ diagrams
def _box(ax, x, y, w, h, text, fc="#EAF1FB", ec="#2E6DA4", size=9, bold=False):
    """One rounded box with centred text."""
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.08", fc=fc, ec=ec, lw=1.4))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=size, fontweight="bold" if bold else "normal", color="#1F3A5F")


def _arrow(ax, x1, y1, x2, y2, text="", dashed=False, above=True, size=8):
    """An arrow, with a label."""
    ax.annotate("", xy=(x2, y2), xytext=(x1, y1), arrowprops=dict(arrowstyle="->", color="#444", lw=1.3, ls="--" if dashed else "-"))
    if text:
        ax.text((x1 + x2) / 2, y1 + (0.09 if above else -0.09), text, ha="center", va="bottom" if above else "top", fontsize=size, color="#333")


def architecture(path):
    """Architecture picture: callers, service, store."""
    fig, ax = plt.subplots(figsize=(10, 4.2))
    ax.set_xlim(0, 10), ax.set_ylim(0, 4.2), ax.axis("off")
    _box(ax, 0.1, 2.6, 2.0, 1.1, "AI agent SDK" + chr(10) + "(Trace A, before gate)", "#FFF4E0", "#E08A00")
    _box(ax, 0.1, 0.5, 2.0, 1.1, "AI agent SDK" + chr(10) + "(Trace B, after decision)", "#FFF4E0", "#E08A00")
    _box(ax, 3.9, 0.4, 2.8, 3.4, "", "#F6F9FE", "#2E6DA4")
    ax.text(5.3, 3.6, "Correlation API", ha="center", fontsize=9, fontweight="bold", color="#1F3A5F")
    _box(ax, 4.05, 2.7, 2.5, 0.6, "Easy Auth: sign-in + role", "#FFFFFF", size=8)
    _box(ax, 4.05, 1.85, 2.5, 0.65, "app.py  routes, errors, log", "#FFFFFF", size=8)
    _box(ax, 4.05, 1.0, 2.5, 0.65, "core.py  the 6 rules (pure)", "#FFFFFF", size=8)
    _box(ax, 4.05, 0.5, 2.5, 0.38, "stores.py  Memory | Cosmos", "#FFFFFF", size=8)
    _box(ax, 8.1, 1.5, 1.8, 1.2, chr(10).join(["Cosmos DB", "container", "'correlation'", "ttl 90 days"]), "#E8F5E9", "#2E7D32")
    _arrow(ax, 2.1, 3.1, 3.9, 3.1, "POST /corr/store")
    _arrow(ax, 2.1, 1.1, 3.9, 1.1, "POST /corr/retrieve")
    _arrow(ax, 6.7, 2.1, 8.1, 2.1, "read, create," + chr(10) + "replace (ETag)")
    ax.text(5.0, 0.12, "Locally: same code, in-memory store, no sign-in, Swagger UI at /docs", ha="center", fontsize=8, style="italic", color="#555")
    fig.savefig(path, dpi=170, bbox_inches="tight"), plt.close(fig)


def sequence(path):
    """Sequence picture of a hand-over across a human approval."""
    names = ["Trace A\n(agent SDK)", "Correlation\nService", "Cosmos DB", "Approver\n(gate)", "Trace B\n(agent SDK)"]
    xs = [0.8, 3.2, 5.6, 7.6, 9.6]
    msgs = [
        (0, 1, "1  POST /corr/store  (btx, corrId, gate G1, Trace A, span)", False),
        (1, 2, "2  create row  status=open", False),
        (2, 1, "3  created", True),
        (1, 0, "4  201 success", True),
        (0, 3, "5  create approval task (after the store)", False),
        (3, 4, "6  decision arrives (21 h later) - Trace B starts", False),
        (4, 1, "7  POST /corr/retrieve  (btx, Trace B, gate G1, decidedAt)", False),
        (1, 2, "8  query partition btx", False),
        (2, 1, "9  rows + ETags", True),
        (1, 1, "10 apply rules 1-6", False),
        (1, 2, "11 replace row IF ETag unchanged -> resumed", False),
        (2, 1, "12 ok (412 = someone else won: re-read, decide again)", True),
        (1, 4, "13 200 Found, Trace A + span, firstContinuation=true", True),
        (4, 4, "14 Span Link  Trace B -> Trace A", False),
    ]
    h = 0.55 * (len(msgs) + 2)
    fig, ax = plt.subplots(figsize=(10, h * 0.5))
    ax.set_xlim(0, 10.4), ax.set_ylim(0, h), ax.axis("off")
    for n, x in zip(names, xs):
        _box(ax, x - 0.7, h - 0.75, 1.4, 0.7, n, "#EAF1FB", "#2E6DA4", size=8, bold=True)
        ax.plot([x, x], [0.1, h - 0.75], color="#9AA7B8", lw=1, ls=":")
    y = h - 1.2
    for a, b, text, dashed in msgs:
        if a == b:
            ax.text(xs[a] + 0.1, y, text, fontsize=7.5, va="center", color="#1F3A5F", fontweight="bold",
                    bbox=dict(boxstyle="round,pad=0.2", fc="#FFF4E0", ec="#E08A00"))
        else:
            _arrow(ax, xs[a], y, xs[b], y, "", dashed)
            ax.text((xs[a] + xs[b]) / 2, y + 0.07, text, ha="center", va="bottom", fontsize=7.2, color="#222")
        y -= 0.55
    fig.savefig(path, dpi=170, bbox_inches="tight"), plt.close(fig)


def lifecycle(path):
    """The life of a row: open -> resumed, plus an added row for a further path."""
    fig, ax = plt.subplots(figsize=(10, 2.6))
    ax.set_xlim(0, 10), ax.set_ylim(0, 2.6), ax.axis("off")
    _box(ax, 0.1, 1.0, 2.2, 1.0, "no row", "#F5F5F5", "#888", bold=True)
    _box(ax, 3.4, 1.0, 2.6, 1.0, "OPEN\nresumeStep = null", "#FFF4E0", "#E08A00", bold=True)
    _box(ax, 7.2, 1.0, 2.6, 1.0, "RESUMED\nresumeStep = main\nresumedByTraceId = B", "#E8F5E9", "#2E7D32", bold=True)
    _arrow(ax, 2.3, 1.5, 3.4, 1.5, "/corr/store")
    _arrow(ax, 6.0, 1.5, 7.2, 1.5, "/corr/retrieve (first path)")
    _box(ax, 7.2, 0.0, 2.6, 0.6, "+ new row 'C1:audit' (further path)", "#E8F5E9", "#2E7D32", size=8)
    ax.annotate("", xy=(8.5, 0.6), xytext=(8.5, 1.0), arrowprops=dict(arrowstyle="->", color="#444", lw=1.2, ls="--"))
    ax.text(8.62, 0.78, "retrieve, other resumeStep", fontsize=7.5, color="#333")
    fig.savefig(path, dpi=170, bbox_inches="tight"), plt.close(fig)


# ------------------------------------------------------------------ word helpers
def shade(cell, hex_):
    """Fill a table cell."""
    pr = cell._tc.get_or_add_tcPr()
    el = OxmlElement("w:shd")
    el.set(qn("w:val"), "clear"), el.set(qn("w:color"), "auto"), el.set(qn("w:fill"), hex_)
    pr.append(el)


def repeat_header(row):
    """Repeat a table's header row on each page; keep rows whole."""
    for tag in ("w:tblHeader", "w:cantSplit"):
        el = OxmlElement(tag)
        row._tr.get_or_add_trPr().append(el)


def table(doc, header, rows, widths, size=8.5, status_col=None):
    """A formatted table. status_col: index of a PASS/FAIL column to colour."""
    t = doc.add_table(rows=1, cols=len(header))
    t.style = "Table Grid"
    t.autofit = False
    for i, h in enumerate(header):
        c = t.rows[0].cells[i]
        c.text = ""
        r = c.paragraphs[0].add_run(h)
        r.bold, r.font.size, r.font.color.rgb = True, Pt(size), RGBColor(255, 255, 255)
        shade(c, NAVY)
    repeat_header(t.rows[0])
    for n, row in enumerate(rows):
        cells = t.add_row().cells
        repeat_header(t.rows[-1]) if False else t.rows[-1]._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for i, v in enumerate(row):
            cells[i].text = ""
            p = cells[i].paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            run = p.add_run(str(v))
            run.font.size = Pt(size)
            if status_col == i:
                run.bold = True
                run.font.color.rgb = RGBColor.from_string(GREEN if v == "PASS" else RED)
            if n % 2:
                shade(cells[i], GREY)
    for row in t.rows:
        for i, w in enumerate(widths):
            row.cells[i].width = Inches(w)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)
    return t


def para(doc, text, bold=False, size=10, color=None, italic=False, after=4):
    """A paragraph."""
    p = doc.add_paragraph()
    r = p.add_run(text)
    r.bold, r.italic, r.font.size = bold, italic, Pt(size)
    if color:
        r.font.color.rgb = RGBColor.from_string(color)
    p.paragraph_format.space_after = Pt(after)
    return p


def bullets(doc, items, size=10):
    """A bulleted list; an item may be (bold lead, rest)."""
    for it in items:
        p = doc.add_paragraph(style="List Bullet")
        p.paragraph_format.space_after = Pt(1)
        if isinstance(it, tuple):
            r = p.add_run(it[0])
            r.bold, r.font.size = True, Pt(size)
            r = p.add_run(it[1])
            r.font.size = Pt(size)
        else:
            p.add_run(it).font.size = Pt(size)


def code(doc, text):
    """A monospace block."""
    t = doc.add_table(rows=1, cols=1)
    t.style = "Table Grid"
    c = t.rows[0].cells[0]
    shade(c, "F4F4F4")
    c.text = ""
    for i, line in enumerate(text.split("\n")):
        p = c.paragraphs[0] if i == 0 else c.add_paragraph()
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(line)
        r.font.name, r.font.size = "Consolas", Pt(8)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def heading(doc, text, level=1, new_page=False):
    """A heading, optionally starting a new page."""
    h = doc.add_heading(text, level)
    for r in h.runs:
        r.font.color.rgb = RGBColor.from_string(NAVY if level == 1 else BLUE)
    h.paragraph_format.page_break_before = new_page
    h.paragraph_format.keep_with_next = True
    return h


# ------------------------------------------------------------------ content helpers
def short(v):
    """A value as short text for a table cell."""
    return "-" if v is None else str(v)


def sent(step):
    """The key request fields of a step, one per line."""
    r = step.get("request")
    if not isinstance(r, dict):
        return "(raw body)" if step["method"] == "POST" else ""
    keys = ["businessTransactionId", "correlationId", "gate", "predecessorTraceId", "predecessorSpanId", "currTraceId",
            "resumeStep", "decidedAt", "taskRef", "aiFlowId", "callers"]
    short_name = {"businessTransactionId": "btx", "predecessorTraceId": "predTrace", "predecessorSpanId": "predSpan",
                  "currTraceId": "currTrace", "correlationId": "corrId"}
    return "\n".join(f"{short_name.get(k, k)} = {r[k]}" for k in keys if r.get(k) is not None)


def answer(step):
    """The key response fields of a step, one per line."""
    r, st = step.get("response"), step["status"]
    if step["path"] == "/corr/retrieve" and isinstance(r, dict) and "Found" in r:
        out = [f"HTTP {st}", f"Found = {r['Found']}"]
        for k in ("firstContinuation", "foundBy", "reason", "warning", "correlationId", "predecessorTraceId", "predecessorSpanId"):
            if r.get(k) is not None:
                out.append(f"{k} = {r[k]}")
        return "\n".join(out)
    if step["path"] == "/corr/store" and isinstance(r, dict) and r.get("success"):
        return f"HTTP {st} {'created' if st == 201 else 'already stored, unchanged'}\nsuccess = true"
    if isinstance(r, dict) and "error" in r:
        return f"HTTP {st}\n{r['error']}: {r['message']}"
    if isinstance(r, dict):
        return f"HTTP {st}\n" + "\n".join(f"{k} = {v}" for k, v in r.items())
    return f"HTTP {st}"


def dbtext(rows):
    """Database rows as short lines."""
    if rows is None:
        return ""
    if not rows:
        return "(no rows)"
    return "\n".join(f"{r['correlationId']} | {r['gate']} | {r['resumeStep'] or '-'} | {r['status']}"
                     + (f" | by {r['resumedByTraceId']}" if r["resumedByTraceId"] else "") for r in rows)


# ------------------------------------------------------------------ the document
def build(results, http_results, out):
    """Write the report."""
    os.makedirs(IMG, exist_ok=True)
    architecture(os.path.join(IMG, "architecture.png"))
    sequence(os.path.join(IMG, "sequence.png"))
    lifecycle(os.path.join(IMG, "lifecycle.png"))

    d = Document()
    sec = d.sections[0]
    sec.orientation, sec.page_width, sec.page_height = WD_ORIENT.LANDSCAPE, Inches(11), Inches(8.5)
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Inches(0.6))
    d.styles["Normal"].font.name, d.styles["Normal"].font.size = "Calibri", Pt(10)

    sc = results["scenarios"]
    npass, nchecks = sum(s["passed"] for s in sc), sum(len(s["checks"]) for s in sc)
    hp = http_results["scenarios"] if http_results else []

    # --- title
    p = d.add_paragraph()
    r = p.add_run("GERNAS Correlation API")
    r.bold, r.font.size, r.font.color.rgb = True, Pt(26), RGBColor.from_string(NAVY)
    para(d, "How it works, the scenarios it handles, and the test results", size=14, color=BLUE, after=2)
    para(d, f"Test report - {date.today():%d %B %Y} - API version as in src/correlation_service/openapi.json - test target: {results['target']}",
         size=9, italic=True, color="666666", after=10)

    heading(d, "1. Summary")
    table(d, ["Result", "Value"], [
        ["Business scenarios run", f"{len(sc)} ({npass} pass, {len(sc) - npass} fail), {nchecks} individual checks"],
        ["Same scenarios over real HTTP (the server Swagger uses)", f"{sum(s['passed'] for s in hp)} of {len(hp)} pass (sign-in, store-down and parallel-caller scenarios run in-process only)" if hp else "not run"],
        ["Unit and acceptance tests", f"{TESTS} Includes the 25 design acceptance cases (29 scenarios, 122 calls, 725 values)"],
        ["Swagger UI / OpenAPI", "/docs and /openapi.json; every endpoint has request and response examples; a test fails if a documented example stops matching the service"],
        ["Not yet verified", "A live Cosmos DB account and a deployed Function App. The Azure code was checked against the real SDKs, but only a run in your Azure environment proves it (checklist in RUNBOOK.md)"],
    ], [3.0, 6.8])
    para(d, "What the service does, in one paragraph", bold=True, size=11, color=NAVY)
    para(d, "An AI flow sometimes stops at a human approval and continues hours later as a different trace. The Correlation API "
            "remembers where the first trace stopped, so the new trace can link back to it. Before the gate, the caller stores the "
            "hand-over (transaction id, gate, trace id, span id). After the decision, the caller retrieves it, and the service answers "
            "with the earlier trace and span and says whether this is the first continuation. The SDK then adds a span link, and both "
            "traces read as one journey.")

    heading(d, "2. Architecture and sequence", new_page=True)
    d.add_picture(os.path.join(IMG, "architecture.png"), width=Inches(8.0))
    d.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
    bullets(d, [("Same code everywhere. ", "app.py is a plain WSGI app. Locally it runs with wsgiref, in Azure inside func.WsgiFunctionApp."),
                ("Stores. ", "MemoryStore for the laptop and tests; CosmosStore for Azure (managed identity, no secrets)."),
                ("core.py is pure. ", "The six matching rules take rows in and give an answer out; no I/O, so they are easy to test."),
                ("No body logging. ", "Logs carry ids, route, status, latency, foundBy and reason only."),
                ("Safe request ids. ", "The caller's X-Request-Id is echoed and logged only when it is at most 128 printable ASCII characters; otherwise a new UUID."),
                ("Starts without the database. ", "Cosmos DB is reached on first use: the app loads even when Cosmos DB or the identity is unavailable; /readyz then answers 503 and calls 503 store_unavailable."),
                ("Clear failures. ", "A container on an unsupported partition key answers 503 with a pointer to the log; an unreadable sign-in header is 401, never 500; 503 answers pass through the Azure Functions host.")])
    heading(d, "The sequence, step by step", 2, new_page=True)
    d.add_picture(os.path.join(IMG, "sequence.png"), width=Inches(8.4))
    d.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER

    heading(d, "3. The matching rules and the data", new_page=True)
    para(d, "Which rows are read first (one of the three ids is enough)", bold=True, size=11, color=NAVY)
    bullets(d, [("1. correlationId ", "- if given and stored, that hand-over's transaction is read, wherever it is; a warning names the stored transaction when the request's differs, so a wrong transaction id never hides a stored hand-over (Scenarios S4, S19)."),
                ("2. businessTransactionId ", "- otherwise the rows of that transaction, if it has any."),
                ("3. aiFlowId (fallback) ", "- if the transaction id is missing or has no rows, the rows stored with that AI flow id, with a warning naming the stored transaction (S19). When those rows belong to several transactions the answer is not found, reason ambiguous: an AI flow id is trusted only when it names one case (S20)."),
                ("Note ", "- a row can only be found by aiFlowId if /corr/store was sent one.")])
    para(d, "Then the service applies the first rule that fits:")
    table(d, ["#", "Situation", "What the service does", "foundBy / reason", "Scenario"], [
        ["1", "An exact id is supplied (correlationId, then taskRef)", "Uses that hand-over. An unknown id gives a warning and the rules continue", "correlationId / taskRef", "S4, S5, S12, S19"],
        ["2", "decidedAt matches a row", "A resend or a parallel path of the same decision; uses the latest matching hand-over", "decidedAt", "S7, S9"],
        ["3", "Exactly one open hand-over (for the gate, if given)", "Uses it", "businessTransactionId [+gate]", "S2, S3, S13"],
        ["4", "More than one open hand-over", "Does not guess. Found=false, nothing changes", "reason = ambiguous", "S10"],
        ["5", "None open, some stored", "Uses the latest, unless a different decision time shows the new hand-over is not stored yet", "reason = not_stored", "S8, S11"],
        ["6", "No rows at all", "Found=false: a first execution, start a trace with no link", "-", "S1"],
    ], [0.3, 2.6, 3.9, 1.8, 1.2])
    para(d, "After a hand-over is chosen, firstContinuation says whether this resume step has already been recorded:", size=10)
    bullets(d, [("First time: ", "the open row is claimed (open -> resumed), or a new row 'correlationId:resumeStep' is added for a further path. firstContinuation = true."),
                ("Repeat: ", "nothing is written. firstContinuation = false, and the same predecessor is returned.")])
    d.add_picture(os.path.join(IMG, "lifecycle.png"), width=Inches(7.6))
    d.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
    para(d, "One row, as stored in the database", bold=True, size=11, color=NAVY)
    table(d, ["Field", "Meaning", "Set when"], [
        ["id / correlationId", "The hand-over id. A further path's row is 'correlationId:resumeStep'", "store"],
        ["businessTransactionId", "The loan transaction (pseudonymised, btx-...). Also the partition key", "store"],
        ["gate, aiFlowId, taskRef", "Which approval; the AI flow; the gate system's task id (optional)", "store"],
        ["predecessorTraceId, predecessorSpanId", "Where Trace A stopped: what the link points to", "store"],
        ["storedAt", "Service clock, strictly increasing: orders the hand-overs", "store"],
        ["status", "open (waiting) or resumed (claimed)", "store, retrieve"],
        ["resumeStep, decidedAt, resumedByTraceId", "Which path continued, the decision time, and Trace B's id", "retrieve"],
        ["ttl", "Seconds to live (90 days). Cosmos deletes the row after that", "store"],
        ["_etag", "Cosmos version tag. A write succeeds only if it is unchanged (this prevents two first continuations)", "Cosmos"],
    ], [2.8, 5.6, 1.4])

    heading(d, "4. How to test it and see the database", new_page=True)
    para(d, "A. Run the whole scenario set (about 2 seconds)", bold=True, size=11, color=NAVY)
    code(d, "python tools/run_scenarios.py                           # in-process, no server\n"
            "python tools/run_scenarios.py --url http://localhost:8080  # against the running service\n"
            "python tools/build_report.py                            # rebuild this document from the results\n"
            f"PYTHONPATH=src python -m unittest discover -s tests     # {TESTS_N} unit + acceptance tests")
    para(d, "B. Try a scenario by hand in Swagger and watch the database", bold=True, size=11, color=NAVY)
    table(d, ["Step", "In Swagger (http://localhost:8080/docs)", "What the database shows"], [
        ["1", "GET /corr/transactions/btx-demo-0001", "[]  (empty)"],
        ["2", "POST /corr/store  (use the example body)", "one row: status open, resumeStep null"],
        ["3", "GET /corr/transactions/btx-demo-0001", "confirm the open row"],
        ["4", "POST /corr/retrieve  (gate + decidedAt + currTraceId)", "answer: Found true, firstContinuation true, Trace A ids"],
        ["5", "GET /corr/transactions/btx-demo-0001", "same row: status resumed, resumedByTraceId = Trace B, decidedAt set"],
        ["6", "POST /corr/retrieve again, same body", "firstContinuation false; no change in the rows"],
        ["7", "POST /corr/retrieve with resumeStep 'audit'", "a second row 'corrId:audit' is added"],
    ], [0.5, 4.8, 4.5])
    para(d, "In Cosmos DB (Azure Portal -> Data Explorer -> correlation -> New SQL Query):", size=10)
    code(d, 'SELECT * FROM c WHERE c.businessTransactionId = "btx-demo-0001" ORDER BY c.storedAt')
    para(d, "The in-memory store is wiped when the service stops. Cosmos documents also show id, ttl, _etag, _rid and _ts.", size=9, italic=True)

    heading(d, "5. Test results", new_page=True)
    table(d, ["ID", "Scenario", "Rule", "Checks", "In-process", "Over HTTP"], [
        [s["id"], s["title"], s["rule"], len(s["checks"]), "PASS" if s["passed"] else "FAIL",
         next(("PASS" if h["passed"] else "FAIL" for h in hp if h["id"] == s["id"]), "n/a")] for s in sc
    ], [0.5, 4.6, 0.7, 0.7, 1.2, 1.2], size=9)
    para(d, "n/a = needs the in-process mode (sign-in headers, a failing store, or parallel callers).", size=9, italic=True)

    para(d, "A defect this test run found and fixed", bold=True, size=11, color=NAVY)
    para(d, "The in-memory store identified rows by correlation id alone, so the id 'C1' used in one transaction made 'C1' in another "
            "transaction look like a duplicate. Cosmos DB only needs ids to be unique inside one transaction (partition), so local runs "
            "and Azure behaved differently. The in-memory store now keys rows by (transaction, id), and a new test "
            "(test_same_id_in_two_transactions_is_two_rows) holds both stores to it. In real use correlation ids are unique, so this "
            "mainly affected testing with short ids such as C1.")

    heading(d, "6. Scenarios in detail", new_page=True)
    para(d, "Each scenario shows the situation, how the service handles it, every call made (key fields only; full payloads are in "
            "docs/scenario_results.json) and the database rows after each call. Rows read: correlationId | gate | resumeStep | status | by trace.",
         size=9, italic=True)
    for i, s in enumerate(sc):
        heading(d, f"{s['id']}  {s['title']}", 2, new_page=(i > 0 and i % 2 == 0 and False))
        para(d, "Situation: ", bold=True, size=9.5, after=0)
        para(d, s["why"], size=9.5, after=2)
        para(d, "How it is handled: ", bold=True, size=9.5, after=0)
        para(d, f"{s['how']}  (rule {s['rule']})", size=9.5, after=3)
        rows = [[n + 1, f"{st['label']}\n{st['method']} {st['path']}", sent(st), answer(st), dbtext(st.get("db_after"))]
                for n, st in enumerate(s["steps"])]
        table(d, ["#", "Call", "Sent", "Answer", "Database after"], rows, [0.3, 2.2, 2.3, 2.6, 2.4], size=8)
        table(d, ["Check", "Result"], [[c["what"], "PASS" if c["ok"] else "FAIL"] for c in s["checks"]], [8.0, 1.0], size=8.5, status_col=1)

    heading(d, "7. Reading the answer (for the SDK developer)", new_page=True)
    table(d, ["Answer", "Meaning", "What the caller does"], [
        ["Found = true, firstContinuation = true", "The earlier trace was found and this is the first path to continue", "Continue the work and add a span link to predecessorTraceId / predecessorSpanId"],
        ["Found = true, firstContinuation = false", "A repeat of a decision or step already recorded", "Do not continue the work again (duplicate delivery); a link is still available"],
        ["Found = false, no reason", "Nothing stored: a first execution", "Start a new trace with no link"],
        ["Found = false, reason = ambiguous", "Several approvals are open and no gate was given", "Send the gate (or correlationId) and retry"],
        ["Found = false, reason = not_stored", "A newer decision whose hand-over is not stored yet", "Wait briefly and retry"],
        ["warning present", "A supplied id was not found; the rules ran anyway", "Log it; check what the gate returned"],
        ["HTTP 400 / 401 / 403", "Bad request / not signed in / role missing", "Fix the request or the identity (not retryable)"],
        ["HTTP 503", "Store unavailable or conflicts persisted", "Log, count, carry on without the link (design: wait at most 2 s)"],
    ], [2.6, 3.6, 3.6])

    heading(d, "8. Limits and what is not verified", 1)
    bullets(d, [("Live Azure. ", "No live Cosmos DB, emulator or deployed Function App was available here. The Azure adapter and Cosmos SDK calls were checked against the real libraries and a Cosmos stand-in; run the nine-point L3 checklist in RUNBOOK.md in your environment."),
                ("Clock. ", "storedAt is strictly increasing per service instance only. Two instances could stamp the same microsecond; this only matters for ordering two hand-overs stored in the same instant."),
                ("Partition key. ", "The container must use /businessTransactionId or /correlation_id. Looking up by aiFlowId alone is a cross-partition query (rare, slower)."),
                ("SDK side. ", "The span link, the 2-second timeout and the failure count are SDK design rules; the SDK was not part of this review.")], size=10)
    para(d, "Tests run on Windows with Python 3.11-compatible code; the service uses only the standard library locally.", size=9, italic=True)

    d.save(out)


def main():
    """Read the results, write the report."""
    res = json.load(open(os.path.join(DOCS, "scenario_results.json"), encoding="utf-8"))
    hp_path = os.path.join(DOCS, "scenario_results_http.json")
    hp = json.load(open(hp_path, encoding="utf-8")) if os.path.exists(hp_path) else None
    out = os.path.join(DOCS, "GERNAS_Correlation_API_Test_Report.docx")
    build(res, hp, out)
    print("wrote", out)


if __name__ == "__main__":
    sys.exit(main())
