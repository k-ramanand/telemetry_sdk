"""The documentation standard: every function and method has a docstring; every setting the code reads is in the README."""
import ast, glob, os, re, unittest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = sorted(glob.glob(os.path.join(ROOT, "src", "correlation_service", "*.py"))) + [os.path.join(ROOT, "function_app", "function_app.py")]


class Docs(unittest.TestCase):
    def test_every_function_and_method_has_a_docstring(self):
        missing = []
        for f in FILES:
            t = ast.parse(open(f, encoding="utf-8").read())
            if not ast.get_docstring(t): missing.append(os.path.basename(f))
            def visit(node, prefix=""):
                for n in node.body:
                    if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
                        if not ast.get_docstring(n): missing.append(f"{os.path.basename(f)}:{prefix}{n.name}")
                        if isinstance(n, ast.ClassDef): visit(n, n.name + ".")
            visit(t)
        self.assertEqual(missing, [])

    def test_every_setting_is_in_the_readme(self):
        names = set()
        for f in FILES:
            src = open(f, encoding="utf-8").read()
            names |= set(re.findall(r'os\.environ(?:\.get)?\(\s*"([A-Z_]+)"', src)) | set(re.findall(r'os\.environ\["([A-Z_]+)"\]', src))
        readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
        self.assertEqual(sorted(n for n in names if f"`{n}`" not in readme), [])


if __name__ == "__main__":
    unittest.main()
