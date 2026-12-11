"""connect-tool tests. No network: a local HTTP server stands for the API and an MCP server."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "skills" / "connect-tool" / "scripts"))

from connect_tool import cli, core, mcp, service, skill, spec  # noqa: E402
from connect_tool.commands import build_request, make_arg  # noqa: E402

FAKE_MCP = HERE / "fake_mcp_server.py"


class Handler(BaseHTTPRequestHandler):
    """Echoes each API request; answers JSON-RPC on /mcp, tools/list as server-sent events."""

    def log_message(self, *args):
        pass

    def _send(self, status, payload, ctype="application/json", headers=None):
        data = payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n).decode() if n else ""

    def _echo(self):
        raw = self._body()
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = raw
        if self.path.startswith("/v1/missing"):
            return self._send(404, {"error": "not found"})
        self._send(200, {"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"),
                         "ctype": self.headers.get("Content-Type"), "body": body})

    def do_GET(self):
        self._echo()

    def do_DELETE(self):
        self._echo()

    def do_PATCH(self):
        self._echo()

    def do_POST(self):
        if self.path != "/mcp":
            return self._echo()
        msg = json.loads(self._body())
        if "id" not in msg:
            return self._send(202, "")
        if msg["method"] == "initialize":
            return self._send(200, {"jsonrpc": "2.0", "id": msg["id"],
                                    "result": {"protocolVersion": "2025-06-18", "capabilities": {}}},
                              headers={"Mcp-Session-Id": "s-1"})
        assert self.headers.get("Mcp-Session-Id") == "s-1"
        sys.path.insert(0, str(HERE))
        from fake_mcp_server import TOOLS
        event = json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": TOOLS}})
        self._send(200, f"event: message\ndata: {event}\n\n", ctype="text/event-stream")


def demo_spec(base):
    return {
        "openapi": "3.0.0", "info": {"title": "Demo API"}, "servers": [{"url": base}],
        "paths": {
            "/items": {
                "get": {"operationId": "listItems", "summary": "List items",
                        "parameters": [{"name": "limit", "in": "query", "schema": {"type": "integer"}}]},
                "post": {"operationId": "createItem", "summary": "Create an item",
                         "requestBody": {"content": {"application/json": {
                             "schema": {"$ref": "#/components/schemas/NewItem"}}}}}},
            "/items/{itemId}": {
                "get": {"operationId": "getItem", "summary": "Get an item",
                        "parameters": [{"$ref": "#/components/parameters/ItemId"}]},
                "delete": {"operationId": "deleteItem", "summary": "Delete an item",
                           "parameters": [{"$ref": "#/components/parameters/ItemId"}]}},
            "/search": {"post": {"operationId": "search", "summary": "Search items",
                                 "requestBody": {"content": {"application/json": {"schema": {
                                     "type": "object", "required": ["query"],
                                     "properties": {"query": {"type": "string"},
                                                    "maxResults": {"type": "integer"},
                                                    "body": {"type": "string"}}}}}}}},
            "/me": {"get": {"operationId": "getMe", "summary": "Current user"}},
        },
        "components": {
            "parameters": {"ItemId": {"name": "itemId", "in": "path", "required": True,
                                      "schema": {"type": "string"}}},
            "schemas": {
                "Base": {"type": "object", "properties": {"meta": {"type": "object"}}},
                "NewItem": {"allOf": [{"$ref": "#/components/schemas/Base"},
                                      {"type": "object", "required": ["name"],
                                       "properties": {"name": {"type": "string"},
                                                      "tags": {"type": "array", "items": {"type": "string"}},
                                                      "kind": {"type": "string", "enum": ["a", "b"]}}}]}},
        },
    }


def run(*argv, stdin=None):
    """Run the CLI; returns (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    old_stdin = sys.stdin
    if stdin is not None:
        sys.stdin = io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
    finally:
        sys.stdin = old_stdin
    return code, out.getvalue(), err.getvalue()


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="connect-tool-test-"))
        self.env = {k: os.environ.get(k) for k in ("CONNECT_TOOL_HOME", "CONNECT_TOOL_SKILLS_DIR", "DEMO_API_KEY",
                                                   "DEMO_BASE_URL")}
        os.environ["CONNECT_TOOL_HOME"] = str(self.tmp / "home")
        os.environ["CONNECT_TOOL_SKILLS_DIR"] = str(self.tmp / "skills")
        for k in ("DEMO_API_KEY", "DEMO_BASE_URL"):
            os.environ.pop(k, None)
        self.spec_file = self.tmp / "openapi.json"
        self.spec_file.write_text(json.dumps(demo_spec(self.url + "/v1")), encoding="utf-8")

    def tearDown(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add_demo(self):
        code, out, err = run("add", "demo", "--spec", str(self.spec_file), "--title", "Demo — items",
                             "--verify", "GET me")
        self.assertEqual(code, 0, err)
        code, out, err = run("login", "demo", stdin="secret-key-123")
        self.assertEqual(code, 0, err)
        return out


class TestPieces(unittest.TestCase):
    def test_pick_and_cut(self):
        data = {"results": [{"title": "A", "url": "a", "x": 1}, {"title": "B", "url": "b", "x": 2}],
                "meta": {"total": {"count": 2}}}
        self.assertEqual(core.pick(data, "results.*.{title,url}"),
                         [{"title": "A", "url": "a"}, {"title": "B", "url": "b"}])
        self.assertEqual(core.pick(data, "meta.{total/count}"), {"total/count": 2})
        self.assertEqual(core.pick(data, "results.1.title"), "B")
        self.assertEqual(core.cut({"t": "abcdef"}, 3), {"t": "abc…"})

    def test_form_pairs(self):
        pairs = list(core.form_pairs({"amount": 5, "metadata": {"a": "b"}, "items": [{"price": "p1"}]}))
        self.assertEqual(pairs, [("amount", "5"), ("metadata[a]", "b"), ("items[0][price]", "p1")])

    def test_build_request(self):
        cmd = {"method": "post", "path": "/items/{itemId}",
               "args": [make_arg("itemId", "path", required=True),
                        make_arg("limit", "query", "integer"),
                        make_arg("parent.id", "body", name_from="parent-id"),
                        make_arg("X-Trace", "header"),
                        make_arg("kind", "body", enum=["a", "b"]),
                        make_arg("tags", "body", "array:string")]}
        method, path, query, body, headers = build_request(
            cmd, {"item-id": "a/b", "limit": "3", "parent-id": "p", "x-trace": "t", "tags": ["x", '["y","z"]']})
        self.assertEqual((method, path), ("POST", "/items/a%2Fb"))
        self.assertEqual(query, [("limit", 3)])
        self.assertEqual(body, {"parent": {"id": "p"}, "tags": ["x", "y", "z"]})
        self.assertEqual(headers, {"X-Trace": "t"})
        with self.assertRaises(core.Fail):
            build_request(cmd, {})
        with self.assertRaises(core.Fail):
            build_request(cmd, {"item-id": "1", "kind": "c"})

    def test_index_spec(self):
        index = spec.index_spec(demo_spec("https://api.example.com/v1"))
        self.assertEqual(index["base_url"], "https://api.example.com/v1")
        self.assertEqual(len(index["ops"]), 6)
        create = spec.find_op(index, "createItem")
        names = {f["n"]: f for f in create["body"]}
        self.assertEqual(set(names), {"meta", "name", "tags", "kind"})
        self.assertTrue(names["name"].get("r"))
        self.assertEqual(names["tags"]["t"], "array:string")
        self.assertEqual(names["kind"]["e"], ["a", "b"])
        delete = spec.find_op(index, "DELETE items/{itemId}")
        self.assertEqual(delete["params"][0]["in"], "path")

    def test_reserved_option_names(self):
        index = spec.index_spec(demo_spec("https://api.example.com"))
        cmd = spec.command_from_op(spec.find_op(index, "search"))
        self.assertIn("api-body", [a["name"] for a in cmd["args"]])
        self.assertIn("max-results", [a["name"] for a in cmd["args"]])

    def test_build_map(self):
        sys.path.insert(0, str(HERE))
        from fake_mcp_server import TOOLS
        index = spec.index_spec(demo_spec("https://api.example.com"))
        entries = {e["tool"]: e for e in mcp.build_map("demo", mcp.normalize(TOOLS), index)}
        expected = {"demo_search": "POST /search", "demo_get_item": "GET /items/{itemId}",
                    "demo_delete_item": "DELETE /items/{itemId}", "demo_create_item": "POST /items"}
        for tool, op in expected.items():
            self.assertEqual((entries[tool]["op"], entries[tool]["status"]), (op, "ok"), tool)
        self.assertEqual(entries["demo_get_item"]["params"], {"id": "path:itemId"})
        self.assertEqual(entries["demo_get_item"]["command"], "get-item")
        self.assertEqual(entries["demo_render_chart"]["status"], "none")


class TestCli(Base):
    def test_add_login_and_calls(self):
        out = self.add_demo()
        self.assertIn("Check: ✓", out)
        code, out, err = run("demo", "cmd", "add", "list", "--op", "listItems")
        self.assertEqual(code, 0, err)
        code, out, err = run("demo", "list", "--limit", "2")
        self.assertEqual(code, 0, err)
        echo = json.loads(out)
        self.assertEqual((echo["method"], echo["path"], echo["auth"]), ("GET", "/v1/items?limit=2",
                                                                         "Bearer secret-key-123"))
        code, out, err = run("demo", "call", "POST", "search", "-d", '{"query": "x"}', "--pick", "body.query")
        self.assertEqual((code, out.strip()), (0, "x"))  # a picked text prints as is
        code, out, err = run("demo", "call", "POST", "items", "-d", '{"a": {"b": 1}}', "--form", "--pick", "body")
        self.assertEqual(out.strip(), "a%5Bb%5D=1")
        code, out, err = run("demo", "call", "DELETE", "items/1")
        self.assertEqual(code, 1)
        self.assertIn("--yes", err)
        code, out, err = run("demo", "call", "GET", "missing")
        self.assertEqual(code, 1)
        self.assertIn("HTTP 404", err)
        code, out, err = run("demo", "list", "--dry-run")
        self.assertIn("Bearer secr…", out)
        self.assertNotIn("secret-key-123", out)

    def test_git_bash_path_and_base_url_override(self):
        self.add_demo()
        os.environ["DEMO_BASE_URL"] = self.url + "/v2"
        code, out, err = run("demo", "call", "GET", "C:/Program Files/Git/me", "--pick", "path")
        self.assertEqual(out.strip(), "/v2/me")

    def test_service_skill(self):
        foreign = self.tmp / "skills" / "other-api"
        foreign.mkdir(parents=True)
        (foreign / "SKILL.md").write_text("---\nname: other-api\n---\nmine\n", encoding="utf-8")
        self.add_demo()
        text = (self.tmp / "skills" / "demo-api" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("name: demo-api", text)
        self.assertIn(skill.MARKER, text)
        self.assertIn("Talk to the user in their language", text)
        code, out, err = run("add", "other", "--base-url", self.url, "--auth", "none")
        self.assertIn("not made by connect-tool", out)
        self.assertEqual((foreign / "SKILL.md").read_text(encoding="utf-8"), "---\nname: other-api\n---\nmine\n")
        code, out, err = run("remove", "demo")
        self.assertEqual(code, 0, err)
        self.assertFalse((self.tmp / "skills" / "demo-api").exists())

    def test_mcp_stdio_import_and_apply(self):
        self.add_demo()
        code, out, err = run("mcp", "import", "demo", "--stdio", sys.executable, str(FAKE_MCP))
        self.assertEqual(code, 0, err)
        self.assertIn("5 MCP tools", out)
        self.assertIn("4 sure", out)
        code, out, err = run("mcp", "apply", "demo")
        self.assertEqual(code, 0, err)
        self.assertIn("4 commands created", out)
        code, out, err = run("demo", "get-item", "abc")
        self.assertEqual(json.loads(out)["path"], "/v1/items/abc")
        code, out, err = run("demo", "create-item", "--name", "n", "--tags", "a", "--tags", "b", "--pick", "body")
        self.assertEqual(json.loads(out), {"name": "n", "tags": ["a", "b"]})
        code, out, err = run("demo", "search", "--query", "q", "--max-results", "3", "--pick", "body")
        self.assertEqual(json.loads(out), {"query": "q", "maxResults": 3})

    def test_mcp_http_import(self):
        self.add_demo()
        code, out, err = run("mcp", "import", "demo", "--url", self.url + "/mcp")
        self.assertEqual(code, 0, err)
        self.assertIn("5 MCP tools", out)
        code, out, err = run("mcp", "import", "demo", "--url", self.url + "/mcp")
        self.assertEqual(code, 1)
        self.assertIn("--force", err)

    def test_python_api(self):
        self.add_demo()
        run("demo", "cmd", "add", "search", "--op", "search")
        res = service("demo").search(query="q", max_results=2)
        self.assertEqual(res["body"], {"query": "q", "maxResults": 2})
        self.assertEqual(service("demo").request("GET", "me")["path"], "/v1/me")

    def test_install_launcher(self):
        code, out, err = run("install", "--bin", str(self.tmp / "bin"))
        self.assertEqual(code, 0, err)
        launcher = (self.tmp / "bin" / "connect-tool").read_text(encoding="utf-8")
        self.assertIn("connect-tool.py", launcher)
        if os.name == "nt":
            self.assertTrue((self.tmp / "bin" / "connect-tool.cmd").exists())


if __name__ == "__main__":
    unittest.main()
