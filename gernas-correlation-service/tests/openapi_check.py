"""Structural checks of an OpenAPI 3 document — the mistakes that break Swagger UI in practice."""
def problems(spec):
    out = []
    def resolve(ref):
        node = spec
        for part in ref.lstrip("#/").split("/"):
            if not isinstance(node, dict) or part not in node: return False
            node = node[part]
        return True
    def walk(x, where):
        if isinstance(x, dict):
            if "$ref" in x and not resolve(x["$ref"]): out.append(f"{where}: unresolved {x['$ref']}")
            for k, v in x.items(): walk(v, f"{where}/{k}")
        elif isinstance(x, list):
            for i, v in enumerate(x): walk(v, f"{where}[{i}]")
    walk(spec, "#")
    if not str(spec.get("openapi", "")).startswith("3."): out.append("openapi version is not 3.x")
    for k in ("title", "version"):
        if not spec.get("info", {}).get(k): out.append(f"info.{k} missing")
    schemes = set(spec.get("components", {}).get("securitySchemes", {}))
    for path, ops in spec.get("paths", {}).items():
        if not path.startswith("/"): out.append(f"{path}: must start with /")
        for method, op in ops.items():
            if method not in ("get", "put", "post", "delete", "patch", "head", "options"): continue
            if not op.get("responses"): out.append(f"{method} {path}: no responses")
            for code, r in op.get("responses", {}).items():
                if not isinstance(code, str) or "description" not in r: out.append(f"{method} {path} {code}: response needs a description")
            for req in op.get("security", spec.get("security", [])):
                for name in req:
                    if name not in schemes: out.append(f"{method} {path}: unknown security scheme {name}")
            for prm in op.get("parameters", []):
                if not prm.get("name") or prm.get("in") not in ("query", "path", "header", "cookie") or "schema" not in prm:
                    out.append(f"{method} {path}: parameter {prm.get('name')} needs name, in and schema")
                if prm.get("in") == "path" and not prm.get("required"): out.append(f"{method} {path}: path parameter {prm['name']} must be required")
            for seg in __import__("re").findall(r"{(\w+)}", path):
                if not any(p.get("in") == "path" and p.get("name") == seg for p in op.get("parameters", [])):
                    out.append(f"{method} {path}: path parameter {seg} not declared")
    return out
