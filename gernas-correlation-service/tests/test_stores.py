"""One contract suite for both stores (Cosmos DB through a fake container), and the concurrency guarantee."""
import sys
import threading
import types
import unittest

import _wsgi  # noqa: F401
from correlation_service.app import Service
from correlation_service.stores import Conflict, MemoryStore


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
            field = "businessTransactionId" if "businessTransactionId" in query else "aiFlowId"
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


class Contract:
    def make(self):
        raise NotImplementedError

    def test_create_read_replace(self):
        s = self.make()
        self.assertTrue(s.create(dict(ROW)))
        self.assertFalse(s.create(dict(ROW)))                     # same id: nothing written
        (r, etag), = s.rows("xyz")
        self.assertEqual(r["gate"], "G1")
        new = s.replace(dict(r, status="resumed"), etag)
        with self.assertRaises(Conflict):
            s.replace(dict(r, status="open"), etag)                # stale etag
        self.assertEqual(s.rows("xyz")[0][0]["status"], "resumed")
        self.assertNotEqual(new, etag)
        self.assertEqual(len(s.rows(None, "flow-xyz")), 1)         # lookup by AI flow id
        self.assertTrue(s.ping())

    def test_fifty_simultaneous_first_calls(self):
        svc = Service(self.make())
        svc.store_handover({k: ROW[k] for k in ("correlationId", "businessTransactionId", "aiFlowId", "gate", "predecessorTraceId", "predecessorSpanId")})
        results, barrier = [], threading.Barrier(50)

        def go(i):
            barrier.wait()
            results.append(svc.retrieve({"businessTransactionId": "xyz", "gate": "G1", "decidedAt": "D1", "currTraceId": f"T{i}"})[1])
        threads = [threading.Thread(target=go, args=(i,)) for i in range(50)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sum(1 for r in results if r["firstContinuation"]), 1)
        self.assertTrue(all(r["Found"] for r in results))


class MemoryContract(Contract, unittest.TestCase):
    def make(self):
        return MemoryStore()


class CosmosContract(Contract, unittest.TestCase):
    def make(self):
        return fake_cosmos()


if __name__ == "__main__":
    unittest.main()


class FailurePaths(unittest.TestCase):
    def test_cosmos_errors_become_store_unavailable(self):
        from _wsgi import call
        from correlation_service.app import make_app
        from correlation_service.stores import Unavailable
        store = fake_cosmos()
        broken = sys.modules["azure.cosmos"].exceptions.CosmosHttpResponseError

        def fail(*a, **k):
            raise broken()
        store._c.query_items = store._c.create_item = store._c.replace_item = store._c.read = fail
        for method in (lambda: store.rows("xyz"), lambda: store.create(dict(ROW)), lambda: store.replace(dict(ROW), "1")):
            with self.assertRaises(Unavailable):
                method()
        self.assertFalse(store.ping())
        r = call(make_app(Service(store)), "POST", "/corr/retrieve", {"businessTransactionId": "xyz", "currTraceId": "T2"})
        self.assertEqual((r["status"], r["body"]["error"]), (503, "store_unavailable"))

    def test_endless_conflicts_give_up_after_three_attempts(self):
        from correlation_service.stores import Unavailable
        store = MemoryStore()
        svc = Service(store)
        svc.store_handover({k: ROW[k] for k in ("correlationId", "businessTransactionId", "gate", "predecessorTraceId", "predecessorSpanId")})

        def always_conflict(row, etag):
            raise Conflict(row["_id"])
        store.replace = always_conflict
        with self.assertRaises(Unavailable):
            svc.retrieve({"businessTransactionId": "xyz", "currTraceId": "T2"})

    def test_clock_never_repeats(self):
        svc = Service(MemoryStore())
        stamps = [svc._now() for _ in range(2000)]
        self.assertEqual(len(set(stamps)), len(stamps))
        self.assertEqual(stamps, sorted(stamps))
