"""Named commands of a service: their arguments, command-line parsing, and the request they build."""
from __future__ import annotations

import argparse
import copy
import json
import sys
import urllib.parse
from pathlib import Path

from .core import fail, scalar, slug

# Options shared by every command: an API argument with one of these names gets the api- prefix.
COMMON = {"body", "qs", "set-header", "dry-run", "pick", "max-chars", "out", "raw", "yes", "timeout",
          "help", "form"}


def make_arg(key, where, typ="string", required=False, enum=None, help_=None, name_from=None, used=None):
    """One argument: `name` is the command-line option, `key` the name on the API side."""
    name = slug(name_from or key) or "value"
    if name in COMMON:
        name = "api-" + name
    if used is not None:
        if name in used:
            name = f"{where}-{name}"
        used.add(name)
    arg = {"name": name, "in": where, "key": key, "type": typ or "string"}
    if required:
        arg["required"] = True
    if enum:
        arg["enum"] = list(enum)[:40]
    if help_:
        arg["help"] = " ".join(str(help_).split())[:240]
    if where == "path":
        arg["positional"] = True
    return arg


def coerce(value, typ):
    base, _, item = (typ or "string").partition(":")
    try:
        if base == "integer":
            return int(value)
        if base == "number":
            f = float(value)
            return int(f) if f.is_integer() and "." not in str(value) else f
        if base == "boolean":
            return value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
        if base == "object":
            return json.loads(value) if isinstance(value, str) else value
        if base == "array":
            items = value if isinstance(value, list) else [value]
            out = []
            for v in items:
                if isinstance(v, str) and v.lstrip().startswith("["):
                    out += [coerce(x, item or "string") for x in json.loads(v)]
                else:
                    out.append(coerce(v, item or "string"))
            return out
        if base == "any" and isinstance(value, str):
            try:
                return json.loads(value)
            except ValueError:
                return value
    except (ValueError, TypeError) as e:
        fail(f"invalid value \"{value}\" for type {typ} ({e})")
    return value


def set_nested(body, key, value):
    parts = key.split(".") if key else []
    if not parts:
        return value
    node = body
    for p in parts[:-1]:
        node = node.setdefault(p, {})
    node[parts[-1]] = value
    return body


def deep_merge(a, b):
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            deep_merge(a[k], v)
        else:
            a[k] = v
    return a


def load_body(text):
    if text is None:
        return None
    if text == "-":
        text = sys.stdin.read()
    elif text.startswith("@"):
        text = Path(text[1:]).expanduser().read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except ValueError as e:
        fail(f"--body must be valid JSON ({e})")


def add_common(p, with_form=False):
    g = p.add_argument_group("common options")
    g.add_argument("-d", "--body", help="JSON merged into the request body; '-' reads stdin, '@file' a file")
    g.add_argument("-q", "--qs", action="append", default=[], metavar="KEY=VALUE", help="extra URL parameter")
    g.add_argument("-H", "--set-header", action="append", default=[], metavar="NAME:VALUE", help="extra header")
    if with_form:
        g.add_argument("--form", action="store_true", help="send the body as x-www-form-urlencoded, not JSON")
    g.add_argument("--pick", action="append", metavar="PATH",
                   help="keep only this path of the result, e.g. results.*.{title,url} (repeatable)")
    g.add_argument("--max-chars", type=int, metavar="N", help="cut every text to N characters")
    g.add_argument("--out", metavar="FILE", help="write the result to this file and print only its path")
    g.add_argument("--raw", action="store_true", help="compact JSON")
    g.add_argument("--dry-run", action="store_true", help="show the request (key masked) without sending it")
    g.add_argument("--yes", action="store_true", help="confirm a deletion (DELETE)")
    g.add_argument("--timeout", type=float, default=60, metavar="S")


def dest(arg):
    return "a_" + arg["name"].replace("-", "_")


def build_parser(service, cname, cmd):
    epilog = f"API: {cmd['method']} {cmd['path']}"
    if cmd.get("from_mcp"):
        epilog += f" (converted from the MCP tool {cmd['from_mcp']})"
    p = argparse.ArgumentParser(prog=f"connect-tool {service} {cname}", description=cmd.get("help"),
                                epilog=epilog, allow_abbrev=False)
    for a in cmd.get("args", []):
        typ = a.get("type", "string")
        extras = []
        if a.get("required"):
            extras.append("required")
        if a.get("enum"):
            extras.append("values: " + ", ".join(map(str, a["enum"])))
        if a.get("in") != "body":
            extras.append(a["in"])
        text = a.get("help", "")
        help_ = (text + (" — " if text and extras else "") + "; ".join(extras)).replace("%", "%%")
        if a.get("positional"):
            p.add_argument(dest(a), nargs="?", metavar=a["name"].upper().replace("-", "_"), help=help_)
        elif typ == "boolean":
            p.add_argument("--" + a["name"], dest=dest(a), action=argparse.BooleanOptionalAction,
                           default=None, help=help_)
        elif typ.startswith("array"):
            p.add_argument("--" + a["name"], dest=dest(a), action="append", metavar="VALUE",
                           help=help_ + " (repeatable, or a JSON array)")
        else:
            p.add_argument("--" + a["name"], dest=dest(a), metavar=typ.split(":")[0].upper(), help=help_)
    add_common(p)
    return p


def build_request(cmd, values, body_extra=None, qs=(), headers=()):
    """Put each value where it belongs (path, URL, header, body) and check the required ones."""
    method = cmd["method"].upper()
    path = cmd["path"]
    query = list((cmd.get("query") or {}).items())
    body = copy.deepcopy(cmd.get("body")) if cmd.get("body") is not None else None
    hdrs = dict(cmd.get("headers") or {})
    extra_q = {item.partition("=")[0] for item in qs}
    missing = []
    for a in cmd.get("args", []):
        v = values.get(a["name"])
        where, key = a.get("in", "body"), a.get("key", a["name"])
        if v is None or v == []:
            given = (where == "body" and isinstance(body_extra, dict) and key.split(".")[0] in body_extra) \
                or (where == "query" and key in extra_q)
            if a.get("required") and not given:
                missing.append(("--" if not a.get("positional") else "") + a["name"])
            continue
        v = coerce(v, a.get("type", "string"))
        if a.get("enum") and not isinstance(v, list) and str(v) not in map(str, a["enum"]):
            fail(f"{a['name']}: \"{v}\" is not one of {', '.join(map(str, a['enum']))}")
        if where == "path":
            path = path.replace("{" + key + "}", urllib.parse.quote(str(v), safe=""))
        elif where == "query":
            query.append((key, v))
        elif where == "header":
            hdrs[key] = scalar(v)
        else:
            body = set_nested({} if body is None else body, key, v)
    if missing:
        fail("missing required argument: " + ", ".join(missing))
    if body_extra is not None:
        if isinstance(body, dict) and isinstance(body_extra, dict):
            deep_merge(body, body_extra)
        else:
            body = body_extra
    for item in qs:
        k, _, v = item.partition("=")
        query.append((k, v))
    for item in headers:
        k, _, v = item.partition(":")
        hdrs[k.strip()] = v.strip()
    return method, path, query, body, hdrs


def values_from_namespace(cmd, ns):
    return {a["name"]: getattr(ns, dest(a), None) for a in cmd.get("args", [])}
