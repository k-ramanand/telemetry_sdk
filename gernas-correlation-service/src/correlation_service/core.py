"""Validation and the retrieve rules (correlation design, sections 2-3), as pure functions with no storage or I/O."""

ROW_FIELDS = ["correlationId", "resumeStep", "businessTransactionId", "aiFlowId", "gate", "predecessorTraceId",
              "predecessorSpanId", "taskRef", "storedAt", "status", "decidedAt", "resumedByTraceId"]
HANDOVER_FIELDS = ["correlationId", "businessTransactionId", "aiFlowId", "gate", "predecessorTraceId",
                   "predecessorSpanId", "taskRef", "storedAt"]
STORE_REQUIRED = ["correlationId", "businessTransactionId", "gate", "predecessorTraceId", "predecessorSpanId"]
STORE_OPTIONAL = ["aiFlowId", "taskRef"]
RETRIEVE_FIELDS = ["businessTransactionId", "aiFlowId", "correlationId", "gate", "currTraceId", "resumeStep",
                   "decidedAt", "taskRef"]
MAX_ID = 256


class Invalid(Exception):
    """A request field is missing or malformed; the message names the field."""


def _id(payload, field, required):
    """One id field of a request, checked.

    Args: payload — the request body; field — the field name; required — whether it must be present.
    Returns: the value, or None when it is absent and optional.
    Raises: Invalid — missing when required, or not a non-empty string of at most MAX_ID characters.
    """
    value = payload.get(field)
    if value is None:
        if required:
            raise Invalid(f"{field} is required")
        return None
    if not isinstance(value, str) or not value or len(value) > MAX_ID:
        raise Invalid(f"{field} must be a non-empty string of at most {MAX_ID} characters")
    return value


def validate_store(payload):
    """The /corr/store request, checked; unknown fields are dropped."""
    out = {f: _id(payload, f, True) for f in STORE_REQUIRED}
    out.update({f: _id(payload, f, False) for f in STORE_OPTIONAL})
    return out


def validate_retrieve(payload):
    """The /corr/retrieve request, checked; resumeStep defaults to "main"; a correlation id, transaction id or AI flow id is needed."""
    out = {f: _id(payload, f, f == "currTraceId") for f in RETRIEVE_FIELDS}
    if out["businessTransactionId"] is None and out["aiFlowId"] is None and out["correlationId"] is None:
        raise Invalid("businessTransactionId, aiFlowId or correlationId is required")
    out["resumeStep"] = out["resumeStep"] or "main"
    return out


def new_row(request, stored_at):
    """The hand-over's row as /corr/store writes it: open, not yet claimed by any resume step."""
    row = {f: None for f in ROW_FIELDS}
    row.update({f: request.get(f) for f in HANDOVER_FIELDS if f != "storedAt"})
    row.update(storedAt=stored_at, status="open")
    return row


def _handovers(rows):
    """The rows grouped by hand-over (correlationId), oldest hand-over first (storedAt never changes)."""
    out = {}
    for row in sorted(rows, key=lambda r: r["storedAt"]):
        out.setdefault(row["correlationId"], []).append(row)
    return out


def decide(rows, req, via="businessTransactionId"):
    """Apply the rules of section 3.3 to one transaction's rows.

    via: the key the rows were found by — businessTransactionId (default), aiFlowId or correlationId.
    Returns (response, change). change is None, ("claim", row) for the open row to replace,
    or ("add", row) for a new row; the caller writes it and decides again if the write conflicts.
    """
    resp = dict(req, predecessorTraceId=None, predecessorSpanId=None, Found=False, firstContinuation=None,
                foundBy=None, reason=None, warning=None)
    gate, decided = req["gate"], req["decidedAt"]
    hid, found_by = None, None
    # rule 1, section 3.3: an exact id — the correlation id, then the gate system's task reference
    if req["correlationId"] is not None:
        if any(r["correlationId"] == req["correlationId"] for r in rows):
            hid, found_by = req["correlationId"], "correlationId"
        else:
            resp["warning"] = "correlationId not found"
    if hid is None and req["taskRef"] is not None:
        hit = [r for r in sorted(rows, key=lambda r: r["storedAt"]) if r["taskRef"] == req["taskRef"]]
        if hit:
            hid, found_by = hit[0]["correlationId"], "taskRef"
        else:
            resp["warning"] = "taskRef not found"
    hands = _handovers([r for r in rows if gate is None or r["gate"] == gate])
    by_key = via + ("+gate" if gate else "")
    # rule 2: the same decision time on a row — a resend, or a parallel path of the same decision; the latest
    if hid is None and decided is not None:
        hit = [k for k, rs in hands.items() if any(r["decidedAt"] == decided for r in rs)]
        if hit:
            hid, found_by = hit[-1], "decidedAt"
    if hid is None:
        open_ = [k for k, rs in hands.items() if any(r["status"] == "open" for r in rs)]
        if len(open_) == 1:                                   # rule 3: exactly one open hand-over
            hid, found_by = open_[0], by_key
        elif len(open_) > 1:                                  # rule 4: ambiguous — no link, nothing changes
            resp["reason"] = "ambiguous"
            return resp, None
        elif hands:                                           # rule 5: none open — the latest, with its guard
            latest = list(hands)[-1]
            stored_decision = hands[latest][0]["decidedAt"]
            if decided is not None and stored_decision is not None and stored_decision != decided:
                resp["reason"] = "not_stored"                 # a new decision whose hand-over is not stored yet
                return resp, None
            hid, found_by = latest, by_key
        else:                                                 # rule 6: no rows — a first execution
            return resp, None
    group = [r for r in rows if r["correlationId"] == hid]
    head = min(group, key=lambda r: r["storedAt"])
    first = not any(r["resumeStep"] == req["resumeStep"] for r in group)
    resp.update(aiFlowId=head["aiFlowId"] or req["aiFlowId"], correlationId=hid, gate=head["gate"],
                predecessorTraceId=head["predecessorTraceId"], predecessorSpanId=head["predecessorSpanId"],
                Found=True, foundBy=found_by, firstContinuation=first)
    if not first:                                             # a repeat: nothing changes
        return resp, None
    open_row = next((r for r in group if r["status"] == "open"), None)
    if open_row is not None:                                  # section 3.5: the first path claims the stored row
        claimed = dict(open_row, resumeStep=req["resumeStep"], status="resumed", decidedAt=decided,
                       resumedByTraceId=req["currTraceId"])
        return resp, ("claim", claimed)
    added = {f: head[f] for f in HANDOVER_FIELDS}             # a further path adds its own row
    added.update(resumeStep=req["resumeStep"], status="resumed", decidedAt=head["decidedAt"],
                 resumedByTraceId=req["currTraceId"])
    return resp, ("add", {f: added.get(f) for f in ROW_FIELDS})
