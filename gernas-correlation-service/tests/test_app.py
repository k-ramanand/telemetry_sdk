"""Every route and status code; sign-in; body limit; request id; OpenAPI matches the routes."""
import base64
import json
import unittest

from _wsgi import call
from correlation_service.app import Service, make_app
from correlation_service.stores import MemoryStore

STORE = {"correlationId": "C1", "businessTransactionId": "xyz", "gate": "G1", "predecessorTraceId": "T1", "predecessorSpanId": "SA1"}


def principal(*roles):
    claims = [{"typ": "roles", "val": r} for r in roles]
    return base64.b64encode(json.dumps({"claims": claims}).encode()).decode()


class Routes(unittest.TestCase):
    def setUp(self):
        self.app = make_app(Service(MemoryStore()))

    def test_store_created_then_unchanged(self):
        self.assertEqual(call(self.app, "POST", "/corr/store", STORE)["status"], 201)
        again = call(self.app, "POST", "/corr/store", STORE)
        self.assertEqual((again["status"], again["body"]["success"]), (200, True))

    def test_retrieve_and_transactions(self):
        call(self.app, "POST", "/corr/store", STORE)
        r = call(self.app, "POST", "/corr/retrieve", {"businessTransactionId": "xyz", "gate": "G1", "currTraceId": "T2"})
        self.assertEqual((r["status"], r["body"]["correlationId"], r["body"]["firstContinuation"]), (200, "C1", True))
        rows = call(self.app, "GET", "/corr/transactions/xyz")["body"]
        self.assertEqual((len(rows), rows[0]["status"], rows[0]["resumedByTraceId"]), (1, "resumed", "T2"))

    def test_errors(self):
        self.assertEqual(call(self.app, "POST", "/corr/store", {"gate": "G1"})["body"]["error"], "invalid")
        self.assertEqual(call(self.app, "POST", "/corr/retrieve", raw=b"not json")["status"], 400)
        self.assertEqual(call(self.app, "POST", "/corr/retrieve", raw=b"[1]")["status"], 400)
        self.assertEqual(call(self.app, "POST", "/corr/store", raw=b"x" * 20000)["status"], 413)
        self.assertEqual(call(self.app, "GET", "/nothing")["status"], 404)
        self.assertEqual(call(self.app, "PUT", "/corr/store", STORE)["status"], 404)

    def test_health_ready_docs_and_request_id(self):
        self.assertEqual(call(self.app, "GET", "/healthz")["body"], {"status": "ok"})
        self.assertEqual(call(self.app, "GET", "/readyz")["status"], 200)
        self.assertIn("swagger-ui", call(self.app, "GET", "/docs")["body"])
        self.assertEqual(call(self.app, "GET", "/healthz", headers={"X-Request-Id": "abc"})["headers"]["X-Request-Id"], "abc")
        down = make_app(Service(MemoryStore()), ready=lambda: False)
        self.assertEqual(call(down, "GET", "/readyz")["status"], 503)

    def test_sign_in(self):
        app = make_app(Service(MemoryStore()), auth="easyauth")
        self.assertEqual(call(app, "POST", "/corr/store", STORE)["status"], 401)
        self.assertEqual(call(app, "POST", "/corr/store", STORE, {"X-MS-CLIENT-PRINCIPAL": principal("Other")})["status"], 403)
        self.assertEqual(call(app, "POST", "/corr/store", STORE, {"X-MS-CLIENT-PRINCIPAL": principal("Correlation.ReadWrite")})["status"], 201)
        self.assertEqual(call(app, "GET", "/healthz")["status"], 200)      # health needs no sign-in

    def test_openapi_documents_every_route(self):
        doc = call(self.app, "GET", "/openapi.json")["body"]
        self.assertEqual(set(doc["paths"]), {"/corr/store", "/corr/retrieve", "/corr/transactions/{businessTransactionId}",
                                             "/healthz", "/readyz", "/openapi.json", "/docs"})


if __name__ == "__main__":
    unittest.main()


class Safety(unittest.TestCase):
    def test_production_refuses_unsafe_settings(self):
        import os
        from correlation_service.app import settings
        for store, auth in (("memory", "easyauth"), ("cosmos", "none")):
            os.environ.update(CS_ENV="prod", CS_STORE=store, CS_AUTH_MODE=auth)
            with self.subTest(store=store, auth=auth), self.assertRaises(SystemExit):
                settings()
        for k in ("CS_ENV", "CS_STORE", "CS_AUTH_MODE"):
            os.environ.pop(k)

    def test_unexpected_error_hides_internals(self):
        class Broken(MemoryStore):
            def rows(self, *a, **k):
                raise RuntimeError("secret detail")
        r = call(make_app(Service(Broken())), "POST", "/corr/retrieve", {"businessTransactionId": "xyz", "currTraceId": "T2"})
        self.assertEqual((r["status"], r["body"]["error"]), (500, "internal"))
        self.assertNotIn("secret", json.dumps(r["body"]))
