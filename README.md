# connect-tool

[Français](README.fr.md)

Connect your tools (Notion, Stripe, Firecrawl, Brevo…) to Claude and other agents through their **REST API** or their **official CLI**, without an MCP server.

- **One command per task.** `connect-tool notion search --query "Roadmap"` instead of a server that loads every tool schema into the context of every session.
- **Small answers.** `--pick 'results.*.{title,url}'` keeps only the fields you need, `--max-chars` cuts long texts, `--out` writes to disk.
- **Built from the vendor's own docs.** The OpenAPI spec is indexed, so every endpoint is reachable, and the everyday tasks become named commands.
- **MCP tools become API commands.** connect-tool reads an MCP server's tool list once, matches each tool with a REST endpoint, and creates commands that call the API directly. The MCP server is never called afterwards.
- **Keys stay on your machine**, in your environment or in `~/.config/connect-tool/.env`.

It is a skill: the agent connects a tool when you ask, then uses it. The engine is a single Python package with no dependencies (Python 3.9+; PyYAML only for specs written in YAML). Windows, macOS and Linux.

## Install

As a skill, for Claude Code and the other agents supported by [skills](https://github.com/vercel-labs/skills):

```bash
npx skills add devohmycode/connect-tool -g -y
```

Or as a Claude Code plugin (the skill then shows as `connect-tool:connect-tool`; use one way or the other, not both):

```text
/plugin marketplace add devohmycode/connect-tool
/plugin install connect-tool@connect-tool
```

The first time it is needed, the skill runs `connect-tool.py install`, which writes a `connect-tool` launcher to `~/.local/bin`. You can also run it yourself, from the folder where the skill was installed:

```bash
python3 ~/.claude/skills/connect-tool/scripts/connect-tool.py install   # `python` on Windows
```

## Use

In Claude, type `/connect-tool` and the tool's name, for example `/connect-tool notion`. The agent finds the vendor's API, CLI and MCP server, connects the best way, asks you for the key, checks it with a real call, and writes a small `notion-api` skill so that later sessions use it when you talk about Notion.

The same steps by hand:

```bash
# 1. Connect the REST API from its OpenAPI spec
connect-tool add firecrawl --spec https://docs.firecrawl.dev/api-reference/v2-openapi.json \
  --title "Firecrawl — scraping, crawl, site map, search" --verify "GET team/credit-usage"

# 2. Save the key (hidden input), then check it
connect-tool login firecrawl
connect-tool firecrawl verify

# 3a. Named commands from the vendor's MCP server: read its tools, review the table, apply
connect-tool mcp import firecrawl --url https://mcp.example.com/mcp --key-env FIRECRAWL_API_KEY
connect-tool mcp apply firecrawl

# 3b. Or one command from one endpoint
connect-tool firecrawl cmd add scrape --op "POST /scrape" --only formats,onlyMainContent

# 4. Use it
connect-tool firecrawl scrape --url https://example.com --formats markdown --pick data.markdown
connect-tool firecrawl ops crawl                       # search the endpoints
connect-tool firecrawl call GET team/credit-usage      # any endpoint
```

## Turning MCP tools into API commands

`connect-tool mcp import <service>` reads the tool list of an MCP server once, over HTTP (`--url`), from a local server (`--stdio <command…>`) or from a file (`--from-file`, for servers that need an OAuth sign-in). Each tool is scored against every endpoint of the spec: words of its name, its arguments, its description, the HTTP verb, and the path parameters it can fill. The result is a table to review:

```text
39 MCP tools; table: ~/.config/connect-tool/mcp/firecrawl.map.json
  20 sure, 17 to review, 2 without a REST equivalent
  ✓ firecrawl_scrape → scrape: POST /scrape (score 0.93, ok)
  ✓ firecrawl_monitor_get → monitor-get: GET /monitor/{monitorId} (score 0.97, ok)
  ? firecrawl_check_crawl_status → check-crawl-status: GET /crawl/{id} (score 0.42, review)
  ✗ firecrawl_save_skill: no close endpoint (no REST equivalent found)
```

You (or the agent) fix the rows marked `?`, then `connect-tool mcp apply` creates one command per `ok` row. Its options come from the tool's schema, each placed where the API expects it (path, query, header or body). A tool with no REST equivalent is dropped, not emulated.

## Commands

| Command | What it does |
|---|---|
| `connect-tool add <name> --spec URL` | Connect a REST API (`--base-url`, `--auth bearer\|header:NAME[:TEMPLATE]\|query:NAME\|basic\|none`, `--key-env`, `--header`, `--setting`, `--verify`) |
| `connect-tool add-cli <name> --cli EXE` | Record an official CLI (`--install`, `--login`, `--verify`) |
| `connect-tool login <name>` | Save the key in `~/.config/connect-tool/.env` (hidden input, or stdin) |
| `connect-tool <name>` | List the service's commands |
| `connect-tool <name> <command> [options]` | Run a command; `--help` shows its options |
| `connect-tool <name> ops [words]` / `op <endpoint>` | Search the spec's endpoints / show one endpoint's parameters |
| `connect-tool <name> call METHOD path` | Call any endpoint (`-d JSON`, `-q k=v`, `-H Name:Value`, `--form`) |
| `connect-tool <name> cmd add <command> --op <endpoint>` | Create a named command from an endpoint (`cmd rm`, `cmd show`) |
| `connect-tool mcp import / map / show / apply <name>` | Turn an MCP server's tools into API commands |
| `connect-tool <name> verify`, `status [--verify]`, `keys`, `list` | Check keys and services |
| `connect-tool run script.py` | Run a Python script that chains calls: `from connect_tool import service` |
| `connect-tool index`, `remove`, `skill`, `install` | Re-index a spec, remove a service, rewrite the service skills, install the launcher |

Every call accepts `--pick PATH`, `--max-chars N`, `--out FILE`, `--raw`, `--dry-run` (shows the request with the key masked) and `--timeout`. A `DELETE` needs `--yes`.

## Files

| Path | Content |
|---|---|
| `~/.config/connect-tool/services/<name>.json` | The service: base URL, authentication, commands ([format](skills/connect-tool/references/service-format.md)) |
| `~/.config/connect-tool/specs/<name>.json` | Compact index of the OpenAPI spec |
| `~/.config/connect-tool/mcp/<name>.tools.json`, `.map.json` | MCP tools read, and the conversion table |
| `~/.config/connect-tool/.env` | Keys (`NAME=value`), read after the environment |
| `~/.claude/skills/<name>-api/` | The service's skill, rewritten after each change (also `~/.agents/skills` when it exists) |

`CONNECT_TOOL_HOME` moves the data folder, `CONNECT_TOOL_SKILLS_DIR` the skill folders (`off` turns them off), and `<SERVICE>_BASE_URL` points a service at a self-hosted or local instance.

## Compared with an MCP server

Measured with Firecrawl, the same search through its MCP server and through `connect-tool firecrawl search … --pick 'data.web.*.{url,title}'`: the same five results in the same order, about 5 KB of answer through the MCP server (with seven tool suggestions nobody asked for) against 0.6 KB through connect-tool. An MCP server also puts its tool schemas into the context of every session; a connect-tool service costs one skill description until it is used.

## Development

```bash
python -m unittest discover -s tests -v
```

The tests need no network: they start a local HTTP server and a fake MCP server.

## License

[MIT](LICENSE)
