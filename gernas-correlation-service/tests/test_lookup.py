"""Which hand-over a retrieve finds: correlationId first (in any transaction), then the business transaction, then — when the transaction id is
missing or nothing is stored for it — the AI flow. A flow id that spans several transactions is refused (ambiguous). Both stores."""
import copy, os, sys, unittest, uuid
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from correlation_service import app as APP, stores as ST

class _X:
    class CosmosHttpResponseError(Exception):
        def __init__(self, status_code=500): self.status_code = status_code
    class CosmosResourceExistsError(CosmosHttpResponseError): pass
    class CosmosAccessConditionFailedError(CosmosHttpResponseError): pass
class _Container:
    """Cosmos DB on /businessTransactionId: single-partition queries need partition_key; cross-partition ones need enable_cross_partition_query."""
    def __init__(self): self.docs = {}
    def read(self): return {"partitionKey": {"paths": ["/businessTransactionId"]}}
    def create_item(self, doc):
        if doc["id"] in self.docs: raise _X.CosmosResourceExistsError(409)
        self.docs[doc["id"]] = dict(doc, _etag=str(uuid.uuid4()))
    def replace_item(self, item, body, etag=None, match_condition=None):
        if self.docs.get(item, {}).get("_etag") != etag: raise _X.CosmosAccessConditionFailedError(412)
        self.docs[item] = dict(body, _etag=str(uuid.uuid4())); return self.docs[item]
    def query_items(self, q, parameters=None, partition_key=None, enable_cross_partition_query=None):
        field = q.split("c.")[1].split(" ")[0]; v = parameters[0]["value"]
        assert partition_key is not None or enable_cross_partition_query, "a query without a partition must say it is cross-partition"
        return [copy.deepcopy(d) for d in self.docs.values() if d.get(field) == v]
def cosmos():
    s = ST.CosmosStore.__new__(ST.CosmosStore); s._c, s._x, s._match, s._ttl, s._pk_field = _Container(), _X, None, 7776000, None; return s
HAND = {"correlationId": "c-demo-0001", "businessTransactionId": "btx-demo-0001", "aiFlowId": "flow-demo-0001", "gate": "G1", "predecessorTraceId": "t1", "predecessorSpanId": "s1"}

class Lookup:
    def setUp(self):
        self.svc = APP.Service(self.store()); self.svc.store_handover(HAND)
    def ask(self, **p): return self.svc.retrieve(dict(p, currTraceId="t2"))[1]
    def test_unknown_transaction_falls_back_to_the_ai_flow(self):
        r = self.ask(businessTransactionId="btx-OTHER", aiFlowId="flow-demo-0001")
        self.assertEqual((r["Found"], r["foundBy"], r["firstContinuation"]), (True, "aiFlowId", True))
        self.assertIn("btx-demo-0001", r["warning"])                       # names the stored transaction, so the caller can correct it
    def test_ai_flow_only_says_it_was_found_by_the_flow(self):
        r = self.ask(aiFlowId="flow-demo-0001"); self.assertEqual((r["Found"], r["foundBy"], r["warning"]), (True, "aiFlowId", None))
    def test_a_known_transaction_is_used_and_the_flow_is_not_needed(self):
        r = self.ask(businessTransactionId="btx-demo-0001", aiFlowId="flow-other"); self.assertEqual((r["Found"], r["foundBy"]), (True, "businessTransactionId"))
    def test_correlation_id_finds_its_hand_over_in_any_transaction(self):
        r = self.ask(businessTransactionId="btx-OTHER", correlationId="c-demo-0001")
        self.assertEqual((r["Found"], r["foundBy"]), (True, "correlationId")); self.assertIn("differs", r["warning"])
    def test_an_unknown_correlation_id_falls_back_with_a_warning(self):
        r = self.ask(businessTransactionId="btx-demo-0001", correlationId="c-nope")
        self.assertEqual((r["Found"], r["foundBy"], r["warning"]), (True, "businessTransactionId", "correlationId not found"))
    def test_nothing_anywhere_is_a_first_execution(self):
        r = self.ask(businessTransactionId="btx-new", aiFlowId="flow-new"); self.assertEqual((r["Found"], r["warning"], r["reason"]), (False, None, None))
    def test_a_flow_spanning_several_transactions_is_refused(self):
        self.svc.store_handover(dict(HAND, correlationId="c-demo-0002", businessTransactionId="btx-demo-0002"))
        r = self.ask(aiFlowId="flow-demo-0001")
        self.assertEqual((r["Found"], r["reason"]), (False, "ambiguous")); self.assertIn("several business transactions", r["warning"])
    def test_the_fallback_claim_is_written_once(self):
        self.assertTrue(self.ask(businessTransactionId="btx-OTHER", aiFlowId="flow-demo-0001")["firstContinuation"])
        self.assertFalse(self.ask(businessTransactionId="btx-OTHER", aiFlowId="flow-demo-0001", decidedAt=None)["firstContinuation"])

def _only_id(self):
    r = self.ask(correlationId="c-demo-0001"); self.assertEqual((r["Found"], r["foundBy"]), (True, "correlationId"))
    r = self.ask(correlationId="c-nope"); self.assertEqual((r["Found"], r["warning"]), (False, "correlationId not found"))
Lookup.test_a_correlation_id_alone_is_enough = _only_id

class MemoryLookup(Lookup, unittest.TestCase): store = staticmethod(ST.MemoryStore)
class CosmosLookup(Lookup, unittest.TestCase): store = staticmethod(cosmos)
if __name__ == "__main__": unittest.main()
