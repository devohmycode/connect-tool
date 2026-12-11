"""A tiny stdio MCP server for the tests: answers initialize and tools/list (two pages)."""
import json
import sys

TOOLS = [
    {"name": "demo_search", "description": "Search items by text.",
     "inputSchema": {"type": "object", "required": ["query"],
                     "properties": {"query": {"type": "string"}, "maxResults": {"type": "integer"}}}},
    {"name": "demo_get_item", "description": "Get one item.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}},
    {"name": "demo_delete_item", "description": "Delete an item.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}},
    {"name": "demo_create_item", "description": "Create an item.",
     "inputSchema": {"type": "object", "required": ["name"],
                     "properties": {"name": {"type": "string"},
                                    "tags": {"type": "array", "items": {"type": "string"}}}}},
    {"name": "demo_render_chart", "description": "Draw a chart in the chat.",
     "inputSchema": {"type": "object", "properties": {"spec": {"type": "object"}}}},
]


def answer(msg):
    method = msg.get("method")
    if method == "initialize":
        return {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake", "version": "1"}}
    if method == "tools/list":
        if (msg.get("params") or {}).get("cursor") == "page2":
            return {"tools": TOOLS[3:]}
        return {"tools": TOOLS[:3], "nextCursor": "page2"}
    return None


def main():
    print("fake MCP server ready (not JSON, must be ignored)", flush=True)
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": answer(msg)}), flush=True)


if __name__ == "__main__":
    main()
