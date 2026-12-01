"""The hardening carried over from the other version of the service: safe request ids, a misconfigured store answers 503,
fallbacks by AI flow and hand-over id, an id unique only within its transaction (as in Cosmos DB), 503 through the Functions host."""
import importlib.util
import json
import os
import sys
import threading
import types
import unittest

from _wsgi import call
from correlation_service.app import Service, make_app
from correlation_service.stores import MemoryStore

STORE = {"correlationId": "C1", "businessTransactionId": "xyz", "gate": "G1", "predecessorTraceId": "T1", "predecessorSpanId": "SA1"}


class Safety(unittest.TestCase):
    def test_request_id_is_echoed_only_when_safe(self):
        app = make_app(Service(MemoryStore()))
        self.assertEqual(call(app, "GET", "/healthz", headers={"X-Request-Id": "req-42"})["headers"]["X-Request-Id"], "req-42")
        for bad in ("a" * 129, "x" + chr(13) + chr(10) + "X-Evil: 1", "caf" + chr(233)):
            with self.subTest(bad=bad[:12]):
                got = call(app, "GET", "/healthz", headers={"X-Request-Id": bad})["headers"]["X-Request-Id"]
                self.assertNotEqual(got, bad)
                self.assertEqual(len(got), 36)                       # a new UUID

    def test_misconfigured_store_is_503_not_500(self):
        class Misconfigured(MemoryStore):
            def rows(self, *a, **k):
                raise ValueError("unsupported partition key ['/correlationId']")
        r = call(make_app(Service(Misconfigured())), "POST", "/corr/retrieve", {"businessTransactionId": "xyz", "currTraceId": "T2"})
        self.assertEqual((r["status"], r["body"]["error"]), (503, "store_unavailable"))


class Fallbacks(unittest.TestCase):
    """aiFlowId and correlationId find a stored hand-over when the transaction id is missing or has no rows."""

    def setUp(self):
        self.app = make_app(Service(MemoryStore()))
        call(self.app, "POST", "/corr/store", dict(STORE, aiFlowId="flow-1"))

    def retrieve(self, **fields):
        return call(self.app, "POST", "/corr/retrieve", dict({"currTraceId": "T2"}, **fields))["body"]

    def test_unknown_transaction_falls_back_to_ai_flow(self):
        r = self.retrieve(businessTransactionId="no-such-btx", aiFlowId="flow-1")
        self.assertTrue(r["Found"])
        self.assertEqual((r["correlationId"], r["predecessorTraceId"], r["firstContinuation"]), ("C1", "T1", True))
        self.assertEqual(r["foundBy"], "aiFlowId")
        self.assertEqual(self.retrieve(businessTransactionId="no-such-btx", aiFlowId="flow-1", gate="G1", currTraceId="T3", resumeStep="b")["foundBy"], "aiFlowId+gate")

    def test_ai_flow_alone(self):
        self.assertTrue(self.retrieve(aiFlowId="flow-1")["Found"])

    def test_existing_transaction_wins_over_ai_flow(self):
        call(self.app, "POST", "/corr/store", dict(STORE, correlationId="C9", businessTransactionId="other", aiFlowId="flow-1", predecessorTraceId="T9"))
        r = self.retrieve(businessTransactionId="other", aiFlowId="flow-1")
        self.assertEqual(r["predecessorTraceId"], "T9")

    def test_correlation_id_found_whatever_the_transaction_says(self):
        r = self.retrieve(businessTransactionId="no-such-btx", correlationId="C1")
        self.assertEqual((r["Found"], r["foundBy"]), (True, "correlationId"))
        r = self.retrieve(correlationId="C1", currTraceId="T3", resumeStep="audit")
        self.assertTrue(r["Found"])

    def test_unknown_everything_is_a_first_execution(self):
        r = self.retrieve(businessTransactionId="nope", aiFlowId="nope", correlationId="nope")
        self.assertFalse(r["Found"])
        self.assertEqual(r["warning"], "correlationId not found")


def fake_cosmos():
    """Stub azure.cosmos / azure.core / azure.identity with a container that answers like Cosmos DB (409, 412)."""
    class HttpError(Exception):
        status_code = 500
    class Exists(HttpError):
        status_code = 409
    class Precondition(HttpError):
        status_code = 412
    class Container:
        def __init__(self):
            self.docs, self.lock, self.v = {}, threading.Lock(), 0
        def query_items(self, query, parameters, partition_key=None, enable_cross_partition_query=False):
            field = next(f for f in ("businessTransactionId", "correlationId", "aiFlowId") if f in query)
            with self.lock:
                return [dict(d) for d in self.docs.values() if d.get(field) == parameters[0]["value"]]
        def create_item(self, body):
            with self.lock:
                key = (body["businessTransactionId"], body["id"])
                if key in self.docs:
                    raise Exists()
                self.v += 1
                self.docs[key] = dict(body, _etag=str(self.v))
        def replace_item(self, item, body, etag, match_condition):
            with self.lock:
                key = (body["businessTransactionId"], item)
                if key not in self.docs or self.docs[key]["_etag"] != etag:
                    raise Precondition()
                self.v += 1
                self.docs[key] = dict(body, _etag=str(self.v))
                return self.docs[key]
        def read(self):
            return {}
    container = Container()
    client = types.SimpleNamespace(get_database_client=lambda d: types.SimpleNamespace(get_container_client=lambda c: container))
    cosmos = types.ModuleType("azure.cosmos")
    cosmos.CosmosClient = lambda endpoint, credential: client
    cosmos.exceptions = types.SimpleNamespace(CosmosHttpResponseError=HttpError, CosmosResourceExistsError=Exists,
                                              CosmosAccessConditionFailedError=Precondition)
    core = types.ModuleType("azure.core"); core.MatchConditions = types.SimpleNamespace(IfNotModified="IfNotModified")
    ident = types.ModuleType("azure.identity"); ident.DefaultAzureCredential = lambda: "managed identity"
    sys.modules.update({"azure": types.ModuleType("azure"), "azure.cosmos": cosmos, "azure.core": core, "azure.identity": ident})
    from correlation_service.stores import CosmosStore
    return CosmosStore("https://fake", "gernas_correlation", "correlation", 90)


ROW = {"_id": "C1", "correlationId": "C1", "resumeStep": None, "businessTransactionId": "xyz", "aiFlowId": "flow-xyz", "gate": "G1",
       "predecessorTraceId": "T1", "predecessorSpanId": "SA1", "taskRef": None, "storedAt": "2026-11-24T00:00:00.000001Z",
       "status": "open", "decidedAt": None, "resumedByTraceId": None}


class SameIdTwoTransactions:
    def make(self):
        raise NotImplementedError

    def test_same_id_in_two_transactions_is_two_rows(self):
        s = self.make()                                            # an id is unique only within one transaction, as in Cosmos DB
        self.assertTrue(s.create(dict(ROW)))
        self.assertTrue(s.create(dict(ROW, businessTransactionId="other")))
        self.assertEqual(len(s.rows("xyz")), 1)
        self.assertEqual(len(s.rows("other")), 1)


class MemorySameId(SameIdTwoTransactions, unittest.TestCase):
    def make(self):
        return MemoryStore()


class CosmosSameId(SameIdTwoTransactions, unittest.TestCase):
    def make(self):
        return fake_cosmos()


class UnreadableSignIn(unittest.TestCase):
    def test_garbage_principal_header_is_401_not_503_or_500(self):
        app = make_app(Service(MemoryStore()), auth="easyauth")
        for bad in ("not-base64!!", "bm90IGpzb24=", "WzEsMl0="):            # not base64 · base64 of "not json" · base64 of a JSON list
            with self.subTest(bad=bad):
                r = call(app, "POST", "/corr/retrieve", {"businessTransactionId": "xyz", "currTraceId": "T2"}, headers={"X-MS-CLIENT-PRINCIPAL": bad})
                self.assertEqual(r["status"], 401)


class LazyConnection(unittest.TestCase):
    """Cosmos DB unreachable, or the identity unavailable, at start-up: the app still loads; readiness and calls answer 503."""

    def test_unreachable_store_loads_then_answers_503(self):
        fake_cosmos()                                               # stub azure.* so CosmosStore can be imported
        cosmos = sys.modules["azure.cosmos"]
        def refuse(endpoint, credential):
            raise ConnectionError("no route to host")
        cosmos.CosmosClient = refuse
        from correlation_service.stores import CosmosStore
        store = CosmosStore("https://unreachable", "gernas_correlation", "correlation", 90)   # does not raise: nothing connects yet
        app = make_app(Service(store))
        self.assertEqual(call(app, "GET", "/healthz")["status"], 200)                      # the app is alive
        self.assertEqual(call(app, "GET", "/readyz")["status"], 503)                       # but not ready
        r = call(app, "POST", "/corr/retrieve", {"businessTransactionId": "xyz", "currTraceId": "T2"})
        self.assertEqual((r["status"], r["body"]["error"]), (503, "store_unavailable"))
        r = call(app, "POST", "/corr/store", dict(STORE))
        self.assertEqual((r["status"], r["body"]["error"]), (503, "store_unavailable"))


class FunctionHost(unittest.TestCase):
    def test_real_adapter_passes_503_through(self):
        """With the real azure-functions package (skipped if not installed): a 503 reaches the caller, not a bare 500."""
        import subprocess
        root = os.path.join(os.path.dirname(__file__), "..")
        code = "; ".join([
            "import sys, os",
            "sys.path[:0] = ['src', 'function_app']",
            "os.environ.update(CS_STORE='cosmos', CS_COSMOS_ENDPOINT='https://127.0.0.1:1/', CS_COSMOS_KEY='dGVzdA==')",
            "import function_app",
            "from correlation_service.app import build",
            "from azure.functions import WsgiMiddleware, HttpRequest",
            "print(WsgiMiddleware(build()).handle(HttpRequest('GET', 'http://x/readyz', body=b'')).status_code)"])
        out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True)
        if "No module named 'azure" in out.stderr:
            self.skipTest("azure-functions / azure-cosmos not installed")
        self.assertEqual(out.stdout.strip(), "503", out.stderr[-500:])


if __name__ == "__main__":
    unittest.main()
