"""Every scenario of the correlation design's acceptance cases, replayed call by call over HTTP, every field compared."""
import json
import os
import unittest

from _wsgi import call
from correlation_service.app import Service, make_app
from correlation_service.stores import MemoryStore

CASES = json.load(open(os.path.join(os.path.dirname(__file__), "acceptance_cases.json")))["cases"]


class Acceptance(unittest.TestCase):
    def test_every_scenario(self):
        calls = values = 0
        for case in CASES:
            for n, scenario in enumerate(case["scenarios"]):
                app = make_app(Service(MemoryStore()))            # a fresh, empty service per scenario
                for i, step in enumerate(scenario["calls"]):
                    got = call(app, "POST", f"/corr/{step['op']}", step["payload"])
                    self.assertIn(got["status"], (200, 201), f"{case['case']}/{n} call {i}: {got['body']}")
                    for field, expected in step["expect"].items():
                        with self.subTest(case=case["case"], scenario=n, call=i, field=field):
                            self.assertEqual(got["body"].get(field), expected)
                        values += 1
                    calls += 1
        print(f"\nacceptance: {len(CASES)} cases, {sum(len(c['scenarios']) for c in CASES)} scenarios, {calls} calls, {values} values")


if __name__ == "__main__":
    unittest.main()
