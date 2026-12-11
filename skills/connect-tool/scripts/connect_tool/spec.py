"""OpenAPI specs (3.x or Swagger 2): loading, compact index, search, and commands built from an endpoint."""
from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path

from .commands import make_arg
from .core import fail

METHODS = ("get", "post", "put", "patch", "delete")


def load_spec(src):
    if re.match(r"https?://", src):
        req = urllib.request.Request(src, headers={"User-Agent": "connect-tool",
                                                   "Accept": "application/json, application/yaml, */*"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                text = r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001 — a readable message for the agent
            fail(f"cannot fetch the spec at {src}: {e}")
    else:
        path = Path(src).expanduser()
        if not path.exists():
            fail(f"spec file not found: {path}")
        text = path.read_text(encoding="utf-8")
    text = text.lstrip("\ufeff")
    if text.lstrip()[:1] in "{[":
        return json.loads(text)
    try:
        import yaml
    except ImportError:
        fail("YAML spec: install PyYAML (pip install pyyaml) or give the JSON version")
    return yaml.safe_load(text)


class Resolver:
    """Resolves local $refs and merges allOf, with bounded depth (schemas can be recursive)."""

    def __init__(self, doc):
        self.doc = doc or {}

    def ref(self, node):
        for _ in range(20):
            if not (isinstance(node, dict) and isinstance(node.get("$ref"), str)):
                break
            ref = node["$ref"]
            if not ref.startswith("#/"):
                return {}
            target = self.doc
            for part in ref[2:].split("/"):
                part = part.replace("~1", "/").replace("~0", "~")
                target = target.get(part, {}) if isinstance(target, dict) else {}
            node = target
        return node if isinstance(node, dict) else {}

    def schema(self, s, depth=0):
        s = self.ref(s)
        if depth > 6 or "allOf" not in s:
            return s
        merged = {"type": "object", "properties": {}, "required": []}
        for part in s["allOf"] + [{k: v for k, v in s.items() if k != "allOf"}]:
            part = self.schema(part, depth + 1)
            merged["properties"].update(part.get("properties") or {})
            merged["required"] += part.get("required") or []
            if part.get("description") and "description" not in merged:
                merged["description"] = part["description"]
        return merged

    def type_of(self, s, depth=0):
        s = self.schema(s, depth)
        t = s.get("type")
        if isinstance(t, list):
            t = next((x for x in t if x != "null"), "string")
        if not t:
            for comb in ("anyOf", "oneOf"):
                if comb in s and depth < 6:
                    types = {self.type_of(x, depth + 1) for x in s[comb]} - {"null"}
                    if types:
                        return types.pop() if len(types) == 1 else "any"
            if "properties" in s:
                return "object"
            return "string" if "enum" in s else "any"
        if t == "array":
            return "array:" + self.type_of(s.get("items") or {}, depth + 1).split(":")[0]
        return t

    def enum_of(self, s):
        s = self.schema(s)
        if "enum" in s:
            return [e for e in s["enum"] if e is not None]
        for comb in ("anyOf", "oneOf"):
            values = [e for x in s.get(comb, []) for e in (self.schema(x).get("enum") or []) if e is not None]
            if values:
                return values
        return None

    def props(self, schema):
        """Top-level properties of a body: [(name, schema, required)]."""
        s = self.schema(schema)
        props, required = dict(s.get("properties") or {}), set(s.get("required") or [])
        if not props:
            for comb in ("oneOf", "anyOf"):
                for i, option in enumerate(s.get(comb, [])):
                    o = self.schema(option)
                    props.update(o.get("properties") or {})
                    if i == 0:
                        required |= set(o.get("required") or [])
        return [(n, p, n in required) for n, p in props.items()]


def _short(text, n=200):
    return " ".join(str(text or "").split())[:n]


def _field(R, name, schema, required, where=None):
    f = {"n": name, "t": R.type_of(schema)}
    if where:
        f["in"] = where
    if required:
        f["r"] = True
    enum = R.enum_of(schema)
    if enum:
        f["e"] = enum[:40]
    desc = _short(R.schema(schema).get("description"))
    if desc:
        f["h"] = desc
    return f


def index_spec(spec):
    R = Resolver(spec)
    if "swagger" in spec:
        host = spec.get("host")
        scheme = (spec.get("schemes") or ["https"])[0]
        base = f"{scheme}://{host}{spec.get('basePath', '')}" if host else ""
    else:
        servers = spec.get("servers") or [{}]
        base = servers[0].get("url", "")
        for var, d in (servers[0].get("variables") or {}).items():
            base = base.replace("{" + var + "}", str(d.get("default", "{" + var + "}")))
    ops = []
    for path, item in (spec.get("paths") or {}).items():
        item = R.ref(item)
        for m in METHODS:
            op = item.get(m)
            if not isinstance(op, dict):
                continue
            params = {}
            for p in list(item.get("parameters") or []) + list(op.get("parameters") or []):
                p = R.ref(p)
                if p.get("name"):
                    params[(p.get("in"), p["name"])] = p
            entry = {"m": m.upper(), "p": path}
            if op.get("operationId"):
                entry["id"] = op["operationId"]
            summary = _short(op.get("summary") or (op.get("description") or "").split("\n")[0], 160)
            if summary:
                entry["s"] = summary
            plist, body, ct = [], [], None
            for (where, name), p in params.items():
                if where == "body":
                    body += [_field(R, n, s, r) for n, s, r in R.props(p.get("schema") or {})]
                elif where == "formData":
                    body.append(_field(R, name, p, p.get("required")))
                    ct = "application/x-www-form-urlencoded"
                elif where in ("path", "query", "header"):
                    f = _field(R, name, p.get("schema") or p, p.get("required") or where == "path", where)
                    if p.get("description"):
                        f["h"] = _short(p["description"])
                    plist.append(f)
            rb = R.ref(op.get("requestBody") or {})
            content = rb.get("content") or {}
            if content:
                ct = next((c for c in content if "json" in c), next(iter(content)))
                schema = (content.get(ct) or {}).get("schema") or {}
                body += [_field(R, n, s, r) for n, s, r in R.props(schema)]
            if plist:
                entry["params"] = plist
            if body:
                entry["body"] = body
            if ct and "json" not in ct:
                entry["ct"] = ct
            ops.append(entry)
    return {"title": (spec.get("info") or {}).get("title", ""), "base_url": base, "ops": ops}


def norm_path(p):
    return "/" + p.strip().lstrip("/")


def find_op(index, ref):
    if not index:
        fail("this service has no indexed spec: `connect-tool index <service> --spec <url>`")
    ref = ref.strip()
    m = re.match(r"^(GET|POST|PUT|PATCH|DELETE)\s+(\S+)$", ref, re.I)
    for op in index["ops"]:
        if m and op["m"] == m.group(1).upper() and norm_path(op["p"]) == norm_path(m.group(2)):
            return op
        if not m and op.get("id", "").lower() == ref.lower():
            return op
    fail(f"endpoint not found: {ref}. `connect-tool <service> ops <words>` lists them.")


def search_ops(index, words, method=None):
    toks = [w.lower() for w in words]
    out = []
    for op in index["ops"]:
        if method and op["m"] != method.upper():
            continue
        hay = " ".join([op["m"], op["p"], op.get("id", ""), op.get("s", "")]).lower()
        if all(t in hay for t in toks):
            out.append(op)
    return out


def describe_op(op):
    lines = [f"{op['m']} {op['p']}" + (f"  [{op['id']}]" if op.get("id") else ""), op.get("s", "")]
    sections = (("Parameters", op.get("params")),
                ("Body" + (f" ({op['ct']})" if op.get("ct") else ""), op.get("body")))
    for title, fields in sections:
        if fields:
            lines.append(f"\n{title}:")
            for f in fields:
                extra = [f["in"]] if f.get("in") else []
                if f.get("r"):
                    extra.append("required")
                if f.get("e"):
                    extra.append("values: " + ", ".join(map(str, f["e"][:12])))
                lines.append(f"  {f['n']} ({f['t']}{'; ' + '; '.join(extra) if extra else ''})"
                             + (f" — {f['h']}" if f.get("h") else ""))
    return "\n".join(lines)


def command_from_op(op, only=None, help_text=None):
    """A named command built from an endpoint; `only` keeps just the listed arguments (plus required ones)."""
    used, args = set(), []
    fields = [(f, f["in"]) for f in op.get("params", []) if f["in"] != "header" or f.get("r")]
    fields += [(f, "body") for f in op.get("body", [])]
    for f, where in fields:
        if only and not f.get("r") and f["n"] not in only:
            continue
        args.append(make_arg(f["n"], where, f.get("t"), f.get("r"), f.get("e"), f.get("h"), used=used))
    cmd = {"method": op["m"], "path": op["p"], "help": help_text or op.get("s", ""), "args": args,
           "op": op.get("id") or f"{op['m']} {op['p']}"}
    if op.get("ct") == "application/x-www-form-urlencoded":
        cmd["ct"] = "form"
    return cmd
