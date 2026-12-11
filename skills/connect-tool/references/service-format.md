# connect-tool file formats

Everything lives in `~/.config/connect-tool/` (or `$CONNECT_TOOL_HOME`). Open these files only to fix by hand what the commands do not cover.

## `services/<name>.json` — a service

```json
{
  "name": "notion",
  "kind": "api",
  "title": "Notion — pages, databases, search",
  "base_url": "https://api.notion.com/v1",
  "auth": {"type": "bearer"},
  "key_env": "NOTION_API_KEY",
  "key_url": "https://www.notion.so/my-integrations",
  "headers": {"Notion-Version": "2022-06-28"},
  "settings": {"workspace": {"env": "NOTION_WORKSPACE"}},
  "spec": "https://…/openapi.json",
  "verify": "GET users/me",
  "commands": {
    "search": {
      "method": "POST", "path": "/search", "help": "Search pages by title.",
      "args": [
        {"name": "query", "in": "body", "key": "query", "type": "string", "required": true, "help": "…"},
        {"name": "page-size", "in": "body", "key": "page_size", "type": "integer"}
      ],
      "body": {"filter": {"property": "object", "value": "page"}},
      "from_mcp": "notion-search"
    }
  }
}
```

- `auth.type`: `bearer`; `header` with `name` and `template` (`"{key}"`, `"Token {key}"`); `query` with `name`; `basic` (the key is `user:password`, or the user alone); `none`.
- `settings`: each `{name}` left in `base_url`, `headers` or a path is read from the given variable.
- `verify`: a command name, or `"METHOD path"`, free and read-only.
- `<SERVICE>_BASE_URL` (environment or `.env`) overrides `base_url`.
- A CLI: `{"name", "kind": "cli", "cli": "gh", "title", "install", "login", "verify": "gh auth status"}`.

An argument: `name` is the option (`--page-size`), `key` the name on the API side, `in` where it goes (`path`, `query`, `header`, `body`). A dotted key (`parent.page_id`) builds a nested object in the body. `type`: `string`, `integer`, `number`, `boolean`, `object` (JSON), `array:<type>` (repeatable option or JSON array), `any`. `positional: true` takes it without an option name (the default for path parameters). `body`, `query` and `headers` at the command level are fixed values, completed by the arguments. `"ct": "form"` sends the body as `x-www-form-urlencoded` (Stripe).

## `mcp/<name>.map.json` — the conversion table

One entry per MCP tool:

```json
{"tool": "firecrawl_scrape", "command": "scrape", "status": "ok", "op": "POST /scrape",
 "params": {"url": "body:url", "formats": "body:formats", "maxAge": "body:maxAge?"}}
```

`status`: `ok` (created by `mcp apply`), `review`, `skip`, `none` (no REST equivalent found). `params`: `where:name` on the API side; a trailing `?` marks a guess; `skip` does not send the argument. Leave `params` empty to let `mcp apply` match the arguments again from the spec. `mcp/<name>.tools.json` keeps the tool list that was read, where the argument types and descriptions come from.

## The service skills

`connect-tool` writes one skill per service, `<name>-api` or `<name>-cli`, to `~/.claude/skills` and, when it exists, `~/.agents/skills`. `$CONNECT_TOOL_SKILLS_DIR` replaces these folders (separated by the path separator), and `off` turns the skills off. A skill folder that connect-tool did not write is never overwritten.
