"""The published contract matches the code's own field lists, and Swagger UI can sign in."""
import json, os, sys, unittest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, os.path.join(ROOT, "src"))
from correlation_service import core as C
from correlation_service.app import make_app, Service
from correlation_service.stores import MemoryStore
from _wsgi import call

SPEC = json.load(open(os.path.join(ROOT, "src", "correlation_service", "openapi.json"), encoding="utf-8"))


class Contract(unittest.TestCase):
    def test_fields_match_the_code(self):
        sc = SPEC["components"]["schemas"]
        self.assertEqual(sc["StoreRequest"]["required"], C.STORE_REQUIRED)
        self.assertEqual(set(sc["StoreRequest"]["properties"]), set(C.STORE_REQUIRED + C.STORE_OPTIONAL))
        self.assertEqual(set(sc["RetrieveRequest"]["properties"]), set(C.RETRIEVE_FIELDS))
        self.assertEqual(set(sc["Row"]["properties"]), set(C.ROW_FIELDS))

    def test_every_corr_operation_needs_a_bearer_token_and_the_rest_do_not(self):
        self.assertIn("bearerAuth", SPEC["components"]["securitySchemes"])
        for path, ops in SPEC["paths"].items():
            for op in ops.values():
                self.assertEqual(bool(op["security"]), path.startswith("/corr/"), path)

    def test_swagger_examples_are_valid_requests(self):
        for path, validate in (("/corr/store", C.validate_store), ("/corr/retrieve", C.validate_retrieve)):
            for name, ex in SPEC["paths"][path]["post"]["requestBody"]["content"]["application/json"]["examples"].items():
                validate(ex["value"])                                   # raises if an example would be rejected

    def test_the_examples_run_in_order_as_the_description_says(self):
        app = make_app(Service(MemoryStore()))
        ex = lambda p: [e["value"] for e in SPEC["paths"][p]["post"]["requestBody"]["content"]["application/json"]["examples"].values()]
        r1, r3, _, by_flow, by_id = ex("/corr/retrieve"); (s2,) = ex("/corr/store")
        self.assertFalse(call(app, "POST", "/corr/retrieve", r1)["body"]["Found"])
        self.assertEqual(call(app, "POST", "/corr/store", s2)["status"], 201)
        b = call(app, "POST", "/corr/retrieve", r3)["body"]; self.assertTrue(b["Found"] and b["firstContinuation"])
        self.assertFalse(call(app, "POST", "/corr/retrieve", r3)["body"]["firstContinuation"])
        b = call(app, "POST", "/corr/retrieve", by_flow)["body"]                # the transaction id is unknown here: found by the AI flow
        self.assertEqual((b["Found"], b["foundBy"]), (True, "aiFlowId")); self.assertIn(s2["businessTransactionId"], b["warning"])
        b = call(app, "POST", "/corr/retrieve", by_id)["body"]                  # by the hand-over's own id
        self.assertEqual((b["Found"], b["foundBy"]), (True, "correlationId"))

    def test_docs_page_and_contract_are_served(self):
        app = make_app(Service(MemoryStore()))
        self.assertEqual(call(app, "GET", "/openapi.json")["status"], 200)
        r = call(app, "GET", "/docs")
        self.assertEqual(r["status"], 200); self.assertIn("SwaggerUIBundle", r["body"]); self.assertIn("persistAuthorization", r["body"])


class Structure(unittest.TestCase):
    def test_the_contract_is_well_formed(self):
        import openapi_check
        self.assertEqual(openapi_check.problems(SPEC), [])


if __name__ == "__main__":
    unittest.main()
