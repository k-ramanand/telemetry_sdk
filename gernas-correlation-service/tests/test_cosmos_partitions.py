"""The Cosmos DB store on either partition key: the decided /businessTransactionId and FAB's provisioned /correlation_id.

On both, the key's property holds the business transaction id: one transaction = one logical partition, found with a
single-partition query — nothing is lost by keeping FAB's /correlation_id container.

A strict stand-in for a Cosmos DB container enforces what matters here: a document's partition is the value at the
container's key path (a missing property means the "missing key" partition); ids are unique per partition; a query
for one partition sees only that partition; a query across partitions must ask for it.
"""
import json, os, re, sys, threading, types, unittest

import _wsgi  # noqa: F401
from _wsgi import call

CASES = json.load(open(os.path.join(os.path.dirname(__file__), "acceptance_cases.json")))["cases"]


class HttpError(Exception):
    status_code = 500
class Exists(HttpError):
    status_code = 409
class Precondition(HttpError):
    status_code = 412
class NotFound(HttpError):
    status_code = 404
class CrossPartitionRequired(HttpError):
    status_code = 400


class StrictContainer:
    def __init__(self, pk_path):
        self.pk_path, self.field = pk_path, pk_path.lstrip("/")
        self.docs, self.lock, self.v = {}, threading.Lock(), 0
        self.cross_partition_queries = 0

    def _pk(self, body):
        return body.get(self.field)                                   # None = the "missing key" partition

    def read(self):
        return {"id": "correlation", "partitionKey": {"paths": [self.pk_path], "kind": "Hash"}}

    def query_items(self, query, parameters, partition_key=None, enable_cross_partition_query=False):
        field = re.search(r"c\.(\w+) = @", query).group(1)
        value = parameters[0]["value"]
        with self.lock:
            if partition_key is not None:
                return [dict(d) for (pk, _), d in self.docs.items() if pk == partition_key and d.get(field) == value]
            if not enable_cross_partition_query:
                raise CrossPartitionRequired()
            self.cross_partition_queries += 1
            return [dict(d) for d in self.docs.values() if d.get(field) == value]

    def create_item(self, body):
        with self.lock:
            key = (self._pk(body), body["id"])
            if key in self.docs:
                raise Exists()
            self.v += 1
            self.docs[key] = dict(body, _etag=str(self.v))

    def replace_item(self, item, body, etag, match_condition):
        with self.lock:
            key = (self._pk(body), item)
            if key not in self.docs:
                raise NotFound()
            if self.docs[key]["_etag"] != etag:
                raise Precondition()
            self.v += 1
            self.docs[key] = dict(body, _etag=str(self.v))
            return self.docs[key]


def make_store(pk_path, container=None):
    container = container or StrictContainer(pk_path)
    client = types.SimpleNamespace(get_database_client=lambda d: types.SimpleNamespace(get_container_client=lambda c: container))
    cosmos = types.ModuleType("azure.cosmos"); cosmos.CosmosClient = lambda endpoint, credential: client
    cosmos.exceptions = types.SimpleNamespace(CosmosHttpResponseError=HttpError, CosmosResourceExistsError=Exists,
                                              CosmosAccessConditionFailedError=Precondition)
    core = types.ModuleType("azure.core"); core.MatchConditions = types.SimpleNamespace(IfNotModified="IfNotModified")
    ident = types.ModuleType("azure.identity"); ident.DefaultAzureCredential = lambda: "managed identity"
    sys.modules.update({"azure": types.ModuleType("azure"), "azure.cosmos": cosmos, "azure.core": core, "azure.identity": ident})
    from correlation_service.stores import CosmosStore
    return CosmosStore("https://fake", "gernas_correlation", "correlation", 90), container


ROW = {"_id": "c-1", "correlationId": "c-1", "resumeStep": None, "businessTransactionId": "btx-1", "aiFlowId": None, "gate": "G1",
       "predecessorTraceId": "T1", "predecessorSpanId": "SA1", "taskRef": None, "storedAt": "2026-11-25T00:00:00.000001Z",
       "status": "open", "decidedAt": None, "resumedByTraceId": None}
KEYS = ["/businessTransactionId", "/correlation_id"]


class PartitionKeys(unittest.TestCase):
    def test_the_trap_a_document_without_the_key_property_is_invisible_to_a_one_partition_query(self):
        c = StrictContainer("/correlation_id")
        c.create_item({"id": "c-1", "correlationId": "c-1", "businessTransactionId": "btx-1"})      # no correlation_id property
        self.assertEqual(c.query_items("SELECT * FROM c WHERE c.businessTransactionId = @b", [{"name": "@b", "value": "btx-1"}],
                                       partition_key="btx-1"), [])                               # what the old code asked
        self.assertEqual(list(c.docs)[0][0], None)                                               # it sits in the missing-key partition

    def test_documents_carry_the_key_property(self):
        for key in KEYS:
            store, c = make_store(key)
            store.create(dict(ROW))
            (pk, _), = c.docs
            self.assertEqual(pk, "btx-1", key)                                   # the partition IS the transaction
            self.assertEqual(store.partition_key, key)
            doc = next(iter(c.docs.values()))
            self.assertEqual(doc["correlationId"], "c-1", key)                   # the hand-over id is untouched
            self.assertEqual(doc["businessTransactionId"], "btx-1", key)
            if key == "/correlation_id":
                self.assertEqual(doc["correlation_id"], "btx-1")                 # FAB's field carries the transaction

    def test_rows_of_a_transaction_are_found_on_both_keys(self):
        for key in KEYS:
            store, c = make_store(key)
            store.create(dict(ROW)); store.create(dict(ROW, _id="c-2", correlationId="c-2", gate="G2"))
            store.create(dict(ROW, _id="c-3", correlationId="c-3", businessTransactionId="btx-other"))
            got = sorted(r["correlationId"] for r, _ in store.rows("btx-1"))
            self.assertEqual(got, ["c-1", "c-2"], key)
            self.assertEqual(c.cross_partition_queries, 0, key)                  # single-partition on both keys
            store.create(dict(ROW, _id="c-4", correlationId="c-4", businessTransactionId="btx-9", aiFlowId="flow-9"))
            self.assertEqual([r["correlationId"] for r, _ in store.rows(aiFlowId="flow-9")], ["c-4"], key)
            self.assertEqual(c.cross_partition_queries, 1, key)                  # only an AI-flow-id-only lookup crosses partitions

    def test_one_claim_wins_a_race_on_both_keys(self):
        for key in KEYS:
            store, _ = make_store(key)
            store.create(dict(ROW))
            claim = dict(ROW, _id="c-1:verify", resumeStep="verify", status="resumed")
            wins = []
            threads = [threading.Thread(target=lambda: wins.append(store.create(dict(claim)))) for _ in range(50)]
            [t.start() for t in threads]; [t.join() for t in threads]
            self.assertEqual(wins.count(True), 1, key)

    def test_every_acceptance_case_on_both_keys(self):
        from correlation_service.app import Service, make_app
        for key in KEYS:
            values = 0
            for case in CASES:
                for n, scenario in enumerate(case["scenarios"]):
                    store, _ = make_store(key)                        # a fresh, empty container per scenario
                    app = make_app(Service(store))
                    for i, step in enumerate(scenario["calls"]):
                        got = call(app, "POST", f"/corr/{step['op']}", step["payload"])
                        self.assertIn(got["status"], (200, 201), f"{key} {case['case']}/{n} call {i}: {got['body']}")
                        for field, expected in step["expect"].items():
                            self.assertEqual(got["body"].get(field), expected, f"{key} {case['case']}/{n} call {i} {field}")
                            values += 1
            self.assertEqual(values, 725, key)

    def test_an_unsupported_key_is_refused_and_not_ready(self):
        for bad in ("/gate", "/correlationId"):                                  # correlationId is the hand-over id's property
            store, _ = make_store(bad)
            self.assertFalse(store.ping(), bad)
            with self.assertRaises(ValueError) as e:
                store.create(dict(ROW))
            if bad == "/correlationId":
                self.assertIn("hand-over id", str(e.exception))

    def test_a_container_without_key_information_uses_the_decided_key(self):
        c = StrictContainer("/businessTransactionId"); c.read = lambda: {}
        store, _ = make_store("/businessTransactionId", c)
        self.assertEqual(store.partition_key, "/businessTransactionId")


if __name__ == "__main__":
    unittest.main()
