"""function_app.py imports with a stub azure.functions and its WSGI application answers."""
import importlib.util
import os
import sys
import types
import unittest

from _wsgi import call


class FunctionApp(unittest.TestCase):
    def test_entry_wraps_the_service(self):
        captured = {}
        fn = types.ModuleType("azure.functions")
        fn.AuthLevel = types.SimpleNamespace(ANONYMOUS="anonymous")
        fn.WsgiFunctionApp = lambda app, http_auth_level: captured.update(app=app, level=http_auth_level) or "function-app"
        sys.modules["azure"] = types.ModuleType("azure")
        sys.modules["azure.functions"] = fn
        path = os.path.join(os.path.dirname(__file__), "..", "function_app", "function_app.py")
        spec = importlib.util.spec_from_file_location("function_app", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual((module.app, captured["level"]), ("function-app", "anonymous"))
        self.assertEqual(call(captured["app"], "GET", "/healthz")["status"], 200)


if __name__ == "__main__":
    unittest.main()
