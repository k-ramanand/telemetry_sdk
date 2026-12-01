"""The rules of section 3.3 and field validation, on the pure core."""
import unittest

import _wsgi  # noqa: F401  (puts src on the path)
from correlation_service.core import Invalid, decide, new_row, validate_retrieve, validate_store


def row(cid, stored, gate="G1", status="open", decided=None, step=None, task=None, btx="xyz"):
    r = new_row({"correlationId": cid, "businessTransactionId": btx, "aiFlowId": "flow-xyz", "gate": gate,
                 "predecessorTraceId": "T" + cid, "predecessorSpanId": "S" + cid, "taskRef": task}, stored)
    r.update(status=status, decidedAt=decided, resumeStep=step)
    return r


def req(**kw):
    base = {"businessTransactionId": "xyz", "currTraceId": "T9"}
    base.update(kw)
    return validate_retrieve(base)


class Rules(unittest.TestCase):
    def test_rule1_correlation_id_wins(self):
        resp, ch = decide([row("C1", "1"), row("C2", "2")], req(correlationId="C1"))
        self.assertEqual((resp["correlationId"], resp["foundBy"], ch[0]), ("C1", "correlationId", "claim"))

    def test_rule1_unknown_id_warns_and_continues(self):
        resp, _ = decide([row("C1", "1")], req(correlationId="C9"))
        self.assertEqual((resp["warning"], resp["foundBy"]), ("correlationId not found", "businessTransactionId"))

    def test_rule1_task_ref(self):
        resp, _ = decide([row("C1", "1", task="T-7"), row("C2", "2")], req(taskRef="T-7"))
        self.assertEqual((resp["correlationId"], resp["foundBy"]), ("C1", "taskRef"))

    def test_rule2_same_decision_time_latest(self):
        rows = [row("C1", "1", status="resumed", decided="D1", step="main"), row("C2", "2", status="resumed", decided="D1", step="main")]
        resp, ch = decide(rows, req(decidedAt="D1", resumeStep="fraud"))
        self.assertEqual((resp["correlationId"], resp["foundBy"], resp["firstContinuation"], ch[0]), ("C2", "decidedAt", True, "add"))

    def test_rule3_one_open(self):
        resp, ch = decide([row("C1", "1", status="resumed", decided="D0", step="main"), row("C2", "2")], req(gate="G1", decidedAt="D1"))
        self.assertEqual((resp["correlationId"], resp["foundBy"], ch[1]["decidedAt"]), ("C2", "businessTransactionId+gate", "D1"))

    def test_rule4_two_open_is_ambiguous(self):
        resp, ch = decide([row("C1", "1"), row("C2", "2")], req())
        self.assertEqual((resp["Found"], resp["reason"], ch), (False, "ambiguous", None))

    def test_rule5_latest_and_its_guard(self):
        rows = [row("C1", "1", status="resumed", decided="D1", step="main")]
        resp, ch = decide(rows, req())                          # no decision time: the latest, a repeat
        self.assertEqual((resp["correlationId"], resp["firstContinuation"], ch), ("C1", False, None))
        resp, ch = decide(rows, req(decidedAt="D2"))            # a different decision: its hand-over is not stored yet
        self.assertEqual((resp["Found"], resp["reason"], ch), (False, "not_stored", None))

    def test_rule6_no_rows(self):
        resp, ch = decide([], req())
        self.assertEqual((resp["Found"], resp["reason"], ch), (False, None, None))

    def test_flow_restored(self):
        resp, _ = decide([row("C1", "1")], req())
        self.assertEqual(resp["aiFlowId"], "flow-xyz")


class Validation(unittest.TestCase):
    def test_store_requires_each_field(self):
        good = {"correlationId": "C1", "businessTransactionId": "xyz", "gate": "G1", "predecessorTraceId": "T1", "predecessorSpanId": "S1"}
        for f in good:
            with self.subTest(field=f), self.assertRaisesRegex(Invalid, f):
                validate_store({k: v for k, v in good.items() if k != f})

    def test_ids_are_bounded_strings(self):
        for bad in ("", 5, "x" * 257):
            with self.subTest(value=bad), self.assertRaises(Invalid):
                validate_retrieve({"businessTransactionId": bad, "currTraceId": "T"})

    def test_retrieve_needs_a_key_and_defaults_main(self):
        with self.assertRaises(Invalid):
            validate_retrieve({"currTraceId": "T"})
        self.assertEqual(validate_retrieve({"aiFlowId": "f", "currTraceId": "T"})["resumeStep"], "main")


if __name__ == "__main__":
    unittest.main()
