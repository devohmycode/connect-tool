"""Convert the tools of an MCP server into API commands.

The MCP server is read once, for its tool list (tools/list): names, descriptions and input schemas.
Each tool is matched with a REST endpoint of the spec; once the table is reviewed, `mcp apply`
creates commands that only call the REST API. No MCP tool is ever called.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .commands import make_arg
from .core import VERSION, env, fail, mcp_dir, read_json, slug, write_json
from .spec import Resolver, find_op

PROTOCOL = "2025-06-18"
INIT = {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "connect-tool", "version": VERSION}}


# ---------------------------------------------------------------- reading the tools

def _sse_messages(text):
    for block in re.split(r"\r?\n\r?\n", text):
        data = "\n".join(line[5:].lstrip() for line in block.splitlines() if line.startswith("data:"))
        if data:
            try:
                yield json.loads(data)
            except ValueError:
                continue


def tools_from_http(url, headers=None, timeout=30):
    """Minimal Streamable HTTP client: initialize, then tools/list (paginated)."""
    state = {"session": None, "version": None}

    def rpc(method, params=None, id_=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if id_ is not None:
            msg["id"] = id_
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
             "User-Agent": f"connect-tool/{VERSION}", **(headers or {})}
        if state["session"]:
            h["Mcp-Session-Id"] = state["session"]
        if state["version"]:
            h["MCP-Protocol-Version"] = state["version"]
        req = urllib.request.Request(url, data=json.dumps(msg).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                state["session"] = r.headers.get("Mcp-Session-Id") or state["session"]
                ctype, text = r.headers.get("Content-Type", ""), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            hint = (" This server requires a sign-in (OAuth): export its tools to a file and pass "
                    "--from-file instead (see the skill).") if e.code in (401, 403) else ""
            fail(f"MCP server: HTTP {e.code} on {method}.{hint}")
        except urllib.error.URLError as e:
            fail(f"cannot reach the MCP server ({url}): {e.reason}")
        if id_ is None:
            return None
        msgs = list(_sse_messages(text)) if "event-stream" in ctype else [json.loads(text or "{}")]
        for m in msgs:
            if m.get("id") == id_:
                if "error" in m:
                    fail(f"MCP server: {m['error'].get('message', m['error'])}")
                return m.get("result") or {}
        fail(f"MCP server: no answer to {method}")

    res = rpc("initialize", INIT, 1)
    state["version"] = res.get("protocolVersion") or PROTOCOL
    rpc("notifications/initialized")
    return _paged(lambda params, i: rpc("tools/list", params, i))


def tools_from_stdio(command, extra_env=None, timeout=90):
    """A local server, started just long enough to read its tool list, then stopped."""
    exe = shutil.which(command[0]) or command[0]
    proc = subprocess.Popen([exe, *command[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env={**os.environ, **(extra_env or {})},
                            text=True, encoding="utf-8", errors="replace", bufsize=1)
    lines = queue.Queue()
    threading.Thread(target=lambda: [lines.put(x) for x in proc.stdout], daemon=True).start()
    deadline = time.monotonic() + timeout

    def send(msg):
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()

    def call(method, params, id_):
        send({"jsonrpc": "2.0", "id": id_, "method": method, "params": params})
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or (proc.poll() is not None and lines.empty()):
                fail(f"local MCP server: no answer to {method}")
            try:
                line = lines.get(timeout=min(left, 1))
            except queue.Empty:
                continue
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if m.get("id") == id_:
                if "error" in m:
                    fail(f"local MCP server: {m['error'].get('message', m['error'])}")
                return m.get("result") or {}

    try:
        call("initialize", INIT, 1)
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return _paged(lambda params, i: call("tools/list", params, i))
    finally:
        proc.kill()
        proc.wait()
        for stream in (proc.stdin, proc.stdout):
            try:
                stream.close()
            except OSError:
                pass


def _paged(fetch):
    tools, cursor, i = [], None, 2
    while True:
        res = fetch({"cursor": cursor} if cursor else {}, i)
        tools += res.get("tools") or []
        cursor, i = res.get("nextCursor"), i + 1
        if not cursor or i > 50:
            return tools


def _find_tools(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in ("tools", "result", "tools_cache"):
            found = _find_tools(data.get(k)) if k in data else []
            if found:
                return found
    return []


def tools_from_file(path):
    """A list of tools, {"tools": [...]}, a tools/list response, or a p2c tool cache."""
    data = read_json(Path(path).expanduser())
    if data is None:
        fail(f"file not found: {path}")
    return _find_tools(data)


def normalize(tools):
    out = []
    for t in tools:
        if isinstance(t, dict) and t.get("name"):
            schema = t.get("inputSchema") or t.get("input_schema") or t.get("parameters") or {}
            out.append({"name": t["name"], "description": (t.get("description") or "").strip(),
                        "inputSchema": schema})
    return out


# ---------------------------------------------------------------- matching a tool with an endpoint

STOP = {"a", "an", "the", "of", "for", "to", "by", "with", "and", "or", "in", "on", "from", "this", "that",
        "is", "be", "api", "v1", "v2", "v3", "using", "use", "given", "specified", "your", "you", "it", "its",
        "as", "at", "can", "will", "return", "tool", "mcp", "into", "about", "which", "when", "one", "more"}
VERBS = {"GET": {"get", "fetch", "retrieve", "read", "show", "view", "describe", "detail", "info"},
         "LIST": {"list", "search", "query", "find", "lookup", "browse"},
         "POST": {"create", "add", "new", "post", "send", "submit", "start", "run", "execute", "generate",
                  "upload", "insert", "make", "invite", "crawl", "extract", "scrape", "map"},
         "PATCH": {"update", "edit", "modify", "patch", "set", "change", "rename", "move"},
         "PUT": {"replace", "put", "upsert"},
         "DELETE": {"delete", "remove", "destroy", "cancel", "archive", "trash", "revoke"}}
GENERIC = {"id", "limit", "offset", "page", "cursor", "pagesize", "perpage", "url", "query", "q", "format",
           "formats", "timeout", "sort", "order"}
METHOD_OF = {"GET": {"GET"}, "LIST": {"GET", "POST"}, "POST": {"POST", "PUT"},
             "PATCH": {"PATCH", "PUT", "POST"}, "PUT": {"PUT", "PATCH"}, "DELETE": {"DELETE"}}


def _stem(w):
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("ches", "shes", "sses", "xes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def words(text):
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(text or ""))
    return [_stem(w) for w in re.split(r"[^A-Za-z0-9]+", text.lower())
            if len(w) > 1 and w not in STOP and not w.isdigit()]


def norm(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _props(tool):
    return (tool.get("inputSchema") or {}).get("properties") or {}


def score(tool, op, noise):
    name_t = [w for w in words(tool["name"]) if w not in noise] or words(tool["name"])
    verbs = {v for w in name_t for v, ws in VERBS.items() if w in ws}
    tparams = {norm(k) for k in _props(tool)}
    strong = set(words(op.get("id", "")) + words(op.get("s", "")) +
                 [w for seg in op["p"].split("/") if seg and not seg.startswith("{") for w in words(seg)])
    oparams = {norm(f["n"]) for f in op.get("params", []) + op.get("body", [])}
    name_s = sum(w in strong for w in name_t) / len(name_t) if name_t else 0
    path_params = [f["n"] for f in op.get("params", []) if f["in"] == "path"]
    id_params = [k for k in tparams if k.endswith("id")]
    matched = tparams & oparams
    # A tool's "id" fills the endpoint's only path parameter, whatever its name (jobId, monitorId…).
    if len(path_params) == 1 and norm(path_params[0]) not in tparams and id_params:
        matched = matched | {id_params[0]}
    weight = {k: 0.3 if k in GENERIC else 1.0 for k in tparams}
    param_s = sum(weight[k] for k in matched) / sum(weight.values()) if tparams else 0.5
    desc = set(words(tool["description"])[:30])
    desc_s = len(desc & (strong | {w for f in op.get("params", []) + op.get("body", []) for w in words(f["n"])})) \
        / len(desc) if desc else 0
    verb_s = (0.15 if any(op["m"] in METHOD_OF[v] for v in verbs) else -0.25) if verbs else 0
    unfilled = [n for n in path_params if norm(n) not in tparams and not (len(path_params) == 1 and id_params)]
    # A resource in the path that the tool's name does not mention usually means another endpoint.
    extra = {w for seg in op["p"].split("/") if seg and not seg.startswith("{") for w in words(seg)} \
        - set(name_t) - noise
    total = 0.45 * name_s + 0.35 * param_s + 0.1 * desc_s + verb_s - 0.2 * len(unfilled) - 0.06 * len(extra)
    return round(max(0.0, min(1.0, total)), 2)


def map_params(tool, op):
    """tool argument → "where:name" on the API side; a trailing "?" marks a guess to check."""
    by_norm = {}
    for f in op.get("params", []):
        by_norm.setdefault(norm(f["n"]), f"{f['in']}:{f['n']}")
    for f in op.get("body", []):
        by_norm.setdefault(norm(f["n"]), f"body:{f['n']}")
    out = {k: by_norm[norm(k)] for k in _props(tool) if norm(k) in by_norm}
    # The remaining ids fill, in order, the path parameters that are still empty.
    free = [f"path:{f['n']}" for f in op.get("params", []) if f["in"] == "path"
            and f"path:{f['n']}" not in out.values()]
    for k in _props(tool):
        if k not in out and norm(k).endswith("id") and free:
            out[k] = free.pop(0)
    for k in _props(tool):
        out.setdefault(k, ("query:" if op["m"] in ("GET", "DELETE") else "body:") + k + "?")
    return {k: out[k] for k in _props(tool)}


def command_name(tool_name, noise):
    parts = [p for p in slug(tool_name).split("-") if p and p not in noise]
    return "-".join(parts) or slug(tool_name)


def build_map(service, tools, index):
    noise = set(words(service)) | set(slug(service).split("-")) | {"mcp", "tool"}
    entries = []
    for tool in tools:
        ranked = sorted(((score(tool, op, noise), op) for op in (index or {}).get("ops", [])),
                        key=lambda x: -x[0])[:3]
        best = ranked[0] if ranked else (0, None)
        second = ranked[1][0] if len(ranked) > 1 else 0
        status = "ok" if best[0] >= 0.5 and best[0] - second >= 0.08 else "review" if best[0] >= 0.2 else "none"
        e = {"tool": tool["name"], "command": command_name(tool["name"], noise), "status": status,
             "op": f"{best[1]['m']} {best[1]['p']}" if best[1] and status != "none" else "",
             "score": best[0],
             "candidates": [f"{op['m']} {op['p']} ({s})" for s, op in ranked if s >= 0.1],
             "description": " ".join(tool["description"].split())[:200]}
        if best[1] and status != "none":
            e["params"] = map_params(tool, best[1])
            # An id the endpoint does not expect: the tool most likely targets another endpoint.
            if status == "ok" and any(v.endswith("?") and norm(k).endswith("id") for k, v in e["params"].items()):
                e["status"] = "review"
        entries.append(e)
    return entries


def map_table(entries):
    lines = []
    for e in entries:
        if e["status"] in ("none", "skip") or not e.get("op"):
            reason = "skipped" if e["status"] == "skip" else "no close endpoint (no REST equivalent found)"
            lines.append(f"  ✗ {e['tool']}: {reason}")
            continue
        mark = "✓" if e["status"] == "ok" else "?"
        lines.append(f"  {mark} {e['tool']} → {e['command']}: {e['op']} (score {e['score']}, {e['status']})")
        guesses = [k for k, v in (e.get("params") or {}).items() if v.endswith("?")]
        if guesses:
            lines.append(f"      guessed arguments: {', '.join(guesses)}")
        if e["status"] == "review" and len(e["candidates"]) > 1:
            lines.append(f"      other candidates: {'; '.join(e['candidates'][1:])}")
    return "\n".join(lines)


def tools_path(service):
    return mcp_dir() / f"{service}.tools.json"


def map_path(service):
    return mcp_dir() / f"{service}.map.json"


def save_tools(service, tools, source):
    write_json(tools_path(service), {"source": source, "tools": tools})


def load_tools(service):
    data = read_json(tools_path(service))
    if not data:
        fail(f"no MCP tools read for {service}: run `connect-tool mcp import {service} …` first")
    return data["tools"]


def apply_map(svc, entries, tools, index, only=None):
    """One command per "ok" entry: arguments come from the tool's schema, placed as the table says."""
    by_name = {t["name"]: t for t in tools}
    created, skipped = [], []
    for e in entries:
        if only and e["tool"] not in only and e["command"] not in only:
            continue
        tool = by_name.get(e["tool"])
        if e.get("status") != "ok" or not e.get("op") or not tool:
            skipped.append(e["tool"])
            continue
        method, _, path = e["op"].partition(" ")
        op = None
        if index:
            try:
                op = find_op(index, e["op"])
            except Exception:  # noqa: BLE001 — an endpoint written by hand, missing from the spec
                op = None
        params = e.get("params") or (map_params(tool, op) if op else {})
        schema = tool.get("inputSchema") or {}
        R, required, used, args = Resolver(schema), set(schema.get("required") or []), set(), []
        for k, prop in _props(tool).items():
            loc = params.get(k) or ("query:" if method.upper() in ("GET", "DELETE") else "body:") + k
            loc = loc.rstrip("?")
            if loc in ("skip", "-", ""):
                continue
            where, _, key = loc.partition(":")
            args.append(make_arg(key or k, where, R.type_of(prop), k in required, R.enum_of(prop),
                                 R.schema(prop).get("description"), name_from=k, used=used))
        first = re.split(r"(?<=[.!?])\s", " ".join(tool["description"].split()), maxsplit=1)[0]
        cmd = {"method": method.upper(), "path": path, "help": first[:220], "args": args, "from_mcp": tool["name"]}
        if op and op.get("ct") == "application/x-www-form-urlencoded":
            cmd["ct"] = "form"
        svc["commands"][e["command"]] = cmd
        created.append(e["command"])
    return created, skipped


def http_headers(args):
    if not args.key_env:
        return {}
    key = env(args.key_env)
    if not key:
        fail(f"variable {args.key_env} is not set (environment or connect-tool .env)")
    return {args.header_name: args.header_template.replace("{key}", key)}
