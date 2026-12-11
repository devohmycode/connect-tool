"""connect-tool command line."""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

from . import mcp as M
from . import skill as S
from .commands import add_common, build_parser, build_request, load_body, make_arg, values_from_namespace
from .core import (RESERVED, VERSION, ApiError, Fail, cut, emit, env, env_file, env_source, fail, load_index,
                   load_service, read_json, request, save_service, service_names, services_dir, set_env,
                   setting_var, slug, specs_dir, trash_dir, write_json)
from .spec import command_from_op, describe_op, find_op, index_spec, load_spec, search_ops

SUBS = {"ops", "op", "call", "cmd", "verify", "help"}

HELP = """connect-tool — your tools through their REST API or official CLI, without an MCP server.

Use a service:
  connect-tool <service>                         the service's commands
  connect-tool <service> <command> [options]     run a command (--help: its options)
  connect-tool <service> ops [words]             endpoints of the spec
  connect-tool <service> op <id | METHOD path>   parameters of an endpoint
  connect-tool <service> call METHOD path [-d JSON] [-q k=v]   any endpoint
  connect-tool <service> verify                  the key check call
  connect-tool run script.py                     a Python script: from connect_tool import service

Connect:
  connect-tool add <name> --spec URL [--base-url URL] [--auth …] [--key-env VAR]   a REST API
  connect-tool add-cli <name> --cli EXE [--login …] [--verify …]   an official CLI
  connect-tool <service> cmd add <name> --op <id | METHOD path>    a named command
  connect-tool mcp import <service> --url URL | --from-file F | --stdio CMD…   MCP tools → table
  connect-tool mcp apply <service>               reviewed table → API commands
  connect-tool login <service>                   save the key (hidden input)

Look after:
  connect-tool list | status [--verify] | keys | index <service> | remove <service> | skill [service…]
  connect-tool install [--bin DIR]               put the `connect-tool` launcher on the PATH
"""


# ---------------------------------------------------------------- shared helpers

def parser(prog, description=None):
    return argparse.ArgumentParser(prog=f"connect-tool {prog}", description=description, allow_abbrev=False)


def short(svc):
    if svc.get("kind") == "cli":
        state = "installed" if shutil.which(svc["cli"]) else "missing"
        return f"CLI {svc['cli']} ({state}) — {svc.get('title', '')}"
    index = load_index(svc["name"])
    var = svc.get("key_env")
    key = f", key {var} {'✓' if env(var) else '✗'}" if var else ", no key"
    ops = f", {len(index['ops'])} endpoints" if index else ""
    return f"API, {len(svc['commands'])} commands{ops}{key} — {svc.get('title', '')}"


def run_verify(svc):
    if svc.get("kind") == "cli":
        if not shutil.which(svc["cli"]):
            return False, "CLI missing" + (f"; install: {svc['install']}" if svc.get("install") else "")
        line = svc.get("verify") or f"{svc['cli']} --version"
        r = subprocess.run(line, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=60)
        return r.returncode == 0, " ".join((r.stdout or r.stderr).split())[:200]
    v = svc.get("verify")
    if not v:
        return None, "no check call (option --verify of `add`)"
    form = False
    if v in svc["commands"]:
        cmd = svc["commands"][v]
        method, path, query, body, headers = build_request(cmd, {})
        form = cmd.get("ct") == "form"
    else:
        method, _, path = v.partition(" ")
        query, body, headers = [], None, {}
    try:
        res = request(svc, method, path, query, body, headers, timeout=30, form=form)
        return True, cut(json.dumps(res, ensure_ascii=False), 200)
    except ApiError as e:
        return False, f"HTTP {e.status}: {cut(json.dumps(e.body, ensure_ascii=False), 200)}"
    except Fail as e:
        return False, str(e)


def send(svc, method, path, query, body, headers, ns, form=False):
    if method.upper() == "DELETE" and not ns.yes and not ns.dry_run:
        fail("this request deletes data: run it again with --yes once the user has agreed")
    res = request(svc, method, path, query, body, headers, ns.dry_run, ns.timeout, form)
    if ns.dry_run:
        print(res)
    else:
        emit(res, ns.pick, ns.max_chars, ns.out, ns.raw)
    return 0


def unmangle(path):
    """Git Bash turns `/users` into `C:/Program Files/Git/users`: give the API path back."""
    m = re.match(r"^[A-Za-z]:[\\/](?:.*?[\\/])?Git[\\/](.*)$", path)
    return "/" + m.group(1).replace("\\", "/") if m else path


def parse_auth(text):
    kind, _, rest = text.partition(":")
    if kind in ("bearer", "basic", "none"):
        return {"type": kind}
    if kind == "header":
        name, _, template = rest.partition(":")
        return {"type": "header", "name": name or "Authorization", "template": template or "{key}"}
    if kind == "query":
        return {"type": "query", "name": rest or "api_key"}
    fail("--auth: bearer, header:NAME[:TEMPLATE with {key}], query:NAME, basic or none")


def refresh_skill(svc):
    written, refused = S.write_skill(svc)
    text = S.note(written, refused)
    if text:
        print(text)


# ---------------------------------------------------------------- general commands

def cmd_list(argv):
    names = service_names()
    if not names:
        print("No connected service: `connect-tool add …` (API) or `connect-tool add-cli …` (CLI).")
    for n in names:
        print(f"{n:<16} {short(load_service(n))}")
    return 0


def cmd_status(argv):
    p = parser("status", "State of the services; --verify runs their check call.")
    p.add_argument("services", nargs="*")
    p.add_argument("--verify", action="store_true")
    ns = p.parse_args(argv)
    for n in ns.services or service_names():
        svc = load_service(n)
        print(f"{n:<16} {short(svc)}")
        if ns.verify:
            ok, msg = run_verify(svc)
            print(f"{'':16} check: {'✓' if ok else '—' if ok is None else '✗'} {msg}")
    return 0


def cmd_keys(argv):
    print(f"Keys are read from the environment, then from {env_file()}\n")
    for n in service_names():
        svc = load_service(n)
        names = [svc.get("key_env")] + [setting_var(svc, s) for s in (svc.get("settings") or {})]
        for var in filter(None, names):
            src = env_source(var)
            print(f"{'✓' if src else '✗'} {n:<14} {var:<28} {src or '—'}")
    return 0


def cmd_login(argv):
    p = parser("login", "Save a service's key in the connect-tool .env file.")
    p.add_argument("service")
    p.add_argument("--set", action="append", default=[], metavar="SETTING=VALUE")
    ns = p.parse_args(argv)
    svc = load_service(ns.service)
    var = svc.get("key_env")
    if var and (svc.get("auth") or {}).get("type") != "none":
        if sys.stdin.isatty():
            if svc.get("key_url"):
                print(f"Create the key here: {svc['key_url']}")
            key = getpass.getpass(f"{var} (hidden input): ").strip()
        else:
            key = sys.stdin.read().strip()
        if key:
            set_env(var, key)
            print(f"{var} saved in {env_file()}.")
    for item in ns.set:
        name, _, value = item.partition("=")
        target = setting_var(svc, name)
        if not target:
            fail(f"unknown setting: {name}")
        set_env(target, value)
        print(f"{target} saved.")
    ok, msg = run_verify(svc)
    if ok is not None:
        print(f"Check: {'✓' if ok else '✗'} {msg}")
    return 0


def cmd_add(argv):
    p = parser("add", "Connect a REST API.")
    p.add_argument("name")
    p.add_argument("--spec", help="URL or file of the OpenAPI spec (JSON or YAML), indexed for `ops`")
    p.add_argument("--base-url", help="API base URL; by default the spec's")
    p.add_argument("--auth", default="bearer", help="bearer (default), header:NAME[:TEMPLATE with {key}], "
                                                    "query:NAME, basic or none")
    p.add_argument("--key-env", help="variable holding the key (default NAME_API_KEY)")
    p.add_argument("--key-url", help="page where the user creates the key")
    p.add_argument("--header", action="append", default=[], metavar="NAME:VALUE", help="fixed header")
    p.add_argument("--setting", action="append", default=[], metavar="NAME=VARIABLE",
                   help="{NAME} in the URL or headers, read from VARIABLE (e.g. subdomain=ZENDESK_SUBDOMAIN)")
    p.add_argument("--title", help="\"Title — what it does\"")
    p.add_argument("--docs")
    p.add_argument("--verify", help="named command, or a free \"GET path\", that checks the key")
    p.add_argument("--replaces", action="append", default=[], help="claude.ai connector or plugin it replaces")
    p.add_argument("--force", action="store_true", help="replace the definition (commands are kept)")
    ns = p.parse_args(argv)
    name = slug(ns.name)
    if name in RESERVED:
        fail(f"\"{name}\" is a connect-tool keyword: choose another name")
    old = read_json(services_dir() / f"{name}.json")
    if old and not ns.force:
        fail(f"{name} already exists: --force replaces its definition (its commands are kept)")
    index = index_spec(load_spec(ns.spec)) if ns.spec else None
    base = ns.base_url or (index or {}).get("base_url") or ""
    if base.startswith("/") and ns.spec and ns.spec.startswith("http"):
        base = urllib.parse.urljoin(ns.spec, base)
    if not base.startswith("http"):
        fail("unknown base URL: pass --base-url" + (f" (the spec says \"{base}\")" if base else ""))
    auth = parse_auth(ns.auth)
    svc = {"name": name, "kind": "api", "title": ns.title or (index or {}).get("title") or name,
           "base_url": base, "auth": auth}
    if auth["type"] != "none":
        svc["key_env"] = ns.key_env or name.upper().replace("-", "_") + "_API_KEY"
    if ns.key_url:
        svc["key_url"] = ns.key_url
    if ns.header:
        svc["headers"] = {k.strip(): v.strip() for k, _, v in (h.partition(":") for h in ns.header)}
    if ns.setting:
        svc["settings"] = {k.strip(): {"env": v.strip()} for k, _, v in (s.partition("=") for s in ns.setting)}
    for field in ("spec", "docs", "verify"):
        if getattr(ns, field):
            svc[field] = getattr(ns, field)
    if ns.replaces:
        svc["replaces"] = ns.replaces
    svc["commands"] = (old or {}).get("commands", {})
    save_service(svc)
    if index:
        write_json(specs_dir() / f"{name}.json", index)
    var = svc.get("key_env")
    print(f"Service {name} connected (REST API): {base}")
    if var:
        print(f"  Key: {var} {'found' if env(var) else f'missing — to add to {env_file()}'}")
    if index:
        print(f"  Spec: {len(index['ops'])} endpoints indexed → `connect-tool {name} ops <words>`")
    refresh_skill(svc)
    print(f"Next: `connect-tool {name} cmd add <name> --op …` for the everyday tasks, "
          f"or `connect-tool mcp import {name} …`, then `connect-tool {name} verify`.")
    return 0


def cmd_add_cli(argv):
    p = parser("add-cli", "Record an official CLI, for the list, the check and its skill.")
    p.add_argument("name")
    p.add_argument("--cli", help="executable (default: the name)")
    p.add_argument("--title")
    p.add_argument("--install", help="documented install command")
    p.add_argument("--login", help="sign-in command")
    p.add_argument("--verify", help="check command (default: <cli> --version)")
    p.add_argument("--docs")
    p.add_argument("--force", action="store_true")
    ns = p.parse_args(argv)
    name = slug(ns.name)
    if name in RESERVED:
        fail(f"\"{name}\" is a connect-tool keyword")
    if (services_dir() / f"{name}.json").exists() and not ns.force:
        fail(f"{name} already exists: --force replaces it")
    svc = {"name": name, "kind": "cli", "cli": ns.cli or name, "title": ns.title or name, "commands": {}}
    for field in ("install", "login", "verify", "docs"):
        if getattr(ns, field):
            svc[field] = getattr(ns, field)
    save_service(svc)
    found = shutil.which(svc["cli"])
    print(f"CLI {svc['cli']} recorded ({'installed: ' + found if found else 'not installed yet'}).")
    refresh_skill(svc)
    return 0


def cmd_remove(argv):
    p = parser("remove", "Remove a service (set aside in removed/, recoverable).")
    p.add_argument("service")
    ns = p.parse_args(argv)
    svc = load_service(ns.service)
    dest = trash_dir() / time.strftime("%Y%m%d-%H%M%S")
    dest.mkdir(parents=True, exist_ok=True)
    moved = []
    for f in (services_dir() / f"{ns.service}.json", specs_dir() / f"{ns.service}.json",
              M.tools_path(ns.service), M.map_path(ns.service)):
        if f.exists():
            target = dest / f"{f.parent.name}-{f.name}"
            f.replace(target)
            moved.append(target.name)
    removed = S.remove_skill(svc)
    print(f"{ns.service} removed; files set aside in {dest} ({', '.join(moved)}). "
          f"The key stays in {env_file()}.")
    if removed:
        print(f"  Skill removed: {', '.join(removed)}")
    return 0


def cmd_index(argv):
    p = parser("index", "(Re)index a service's OpenAPI spec.")
    p.add_argument("service")
    p.add_argument("--spec")
    ns = p.parse_args(argv)
    svc = load_service(ns.service)
    src = ns.spec or svc.get("spec")
    if not src:
        fail("no known spec: pass --spec <url or file>")
    index = index_spec(load_spec(src))
    write_json(specs_dir() / f"{svc['name']}.json", index)
    svc["spec"] = src
    save_service(svc)
    print(f"{len(index['ops'])} endpoints indexed for {svc['name']}.")
    refresh_skill(svc)
    return 0


def cmd_skill(argv):
    p = parser("skill", "Rewrite the skill of each service (all by default).")
    p.add_argument("services", nargs="*")
    ns = p.parse_args(argv)
    if not S.skill_dirs():
        print("Skills are turned off (CONNECT_TOOL_SKILLS_DIR=off).")
    for name, written, refused in S.sync(ns.services):
        print(f"{name}:\n{S.note(written, refused) or '  nothing written'}")
    return 0


def cmd_run(argv):
    if not argv:
        fail("usage: connect-tool run script.py [arguments]")
    sys.argv = list(argv)
    runpy.run_path(argv[0], run_name="__main__")
    return 0


def _write(path, text, newline):
    with open(path, "w", encoding="utf-8", newline=newline) as f:
        f.write(text)


def cmd_install(argv):
    p = parser("install", "Create the `connect-tool` launcher in a folder of your PATH.")
    p.add_argument("--bin", help="folder for the launcher (default ~/.local/bin)")
    ns = p.parse_args(argv)
    folder = Path(ns.bin).expanduser() if ns.bin else Path.home() / ".local" / "bin"
    folder.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve().parents[1] / "connect-tool.py"
    py = Path(sys.executable)
    sh = folder / "connect-tool"
    _write(sh, f'#!/bin/sh\n# connect-tool launcher, written by `connect-tool install`\n'
               f'exec "{py.as_posix()}" "{script.as_posix()}" "$@"\n', "\n")
    sh.chmod(0o755)
    made = [str(sh)]
    if os.name == "nt":
        cmd = folder / "connect-tool.cmd"
        _write(cmd, f'@echo off\r\nrem connect-tool launcher, written by `connect-tool install`\r\n'
                    f'"{py}" "{script}" %*\r\n', "")
        made.append(str(cmd))
    entries = set()
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        try:
            entries.add(Path(entry).expanduser().resolve())
        except (OSError, ValueError):
            continue
    print(f"Launcher written: {', '.join(made)}")
    print(f"It runs {script}")
    if folder.resolve() not in entries:
        print(f"{folder} is not on your PATH: add it to your shell profile "
              f"(export PATH=\"{folder.as_posix()}:$PATH\") or to the Windows user PATH, then open a new terminal.")
    return 0


# ---------------------------------------------------------------- MCP conversion

MCP_HELP = """connect-tool mcp — turn the tools of an MCP server into API commands (REST only).

  connect-tool mcp import <service> --url URL [--key-env VAR] [--header-name H] [--header-template T]
  connect-tool mcp import <service> --from-file tools.json
  connect-tool mcp import <service> [--env K=V] --stdio COMMAND ARGS…   (--stdio last)
      reads the tool list once, matches each tool with an endpoint of the spec, writes the table
  connect-tool mcp map <service> --force   rebuild the table (after a spec change)
  connect-tool mcp show <service>          print the table
  connect-tool mcp apply <service> [--only tool,tool]   create the commands of the "ok" rows
"""


def do_map(name, tools, force):
    path = M.map_path(name)
    if path.exists() and not force:
        fail(f"a table already exists ({path}): --force rebuilds it and loses your corrections")
    index = load_index(name)
    entries = M.build_map(name, tools, index)
    write_json(path, entries)
    count = {s: sum(e["status"] == s for e in entries) for s in ("ok", "review", "none")}
    print(f"{len(tools)} MCP tools; table: {path}")
    print(f"  {count['ok']} sure, {count['review']} to review, {count['none']} without a REST equivalent")
    if not index:
        print("  No indexed spec, so no automatic matching. Index it (`connect-tool index`), "
              f"then `connect-tool mcp map {name} --force`, or fill in \"op\" by hand.")
    print(M.map_table(entries))
    print(f"\nNext: check every row, fix the table (status ok | review | skip, op, params "
          f"\"where:name\"), then `connect-tool mcp apply {name}`.")


def cmd_mcp(argv):
    sub, rest = (argv[0], argv[1:]) if argv else ("help", [])
    if sub == "import":
        p = parser("mcp import", "Read the tools of an MCP server and match them with REST endpoints.")
        p.add_argument("service")
        p.add_argument("--key-env", help="variable holding the key sent to the server (--url)")
        p.add_argument("--header-name", default="Authorization")
        p.add_argument("--header-template", default="Bearer {key}")
        p.add_argument("--env", action="append", default=[], metavar="K=V", help="environment for --stdio")
        p.add_argument("--force", action="store_true")
        src = p.add_mutually_exclusive_group(required=True)
        src.add_argument("--url")
        src.add_argument("--from-file")
        src.add_argument("--stdio", nargs=argparse.REMAINDER)
        ns = p.parse_args(rest)
        svc = load_service(ns.service)
        if svc.get("kind") == "cli":
            fail("the conversion targets a REST API: connect the API first with `connect-tool add`")
        if M.map_path(svc["name"]).exists() and not ns.force:
            fail(f"a table already exists ({M.map_path(svc['name'])}): --force rebuilds it")
        if ns.url:
            tools, source = M.tools_from_http(ns.url, M.http_headers(ns)), ns.url
        elif ns.stdio:
            extra = {}
            for item in ns.env:
                k, _, v = item.partition("=")
                extra[k] = re.sub(r"\$\{(\w+)\}", lambda m: env(m.group(1)) or "", v)
            tools, source = M.tools_from_stdio(ns.stdio, extra), "stdio: " + " ".join(ns.stdio)
        else:
            tools, source = M.tools_from_file(ns.from_file), ns.from_file
        tools = M.normalize(tools)
        if not tools:
            fail("no tool found")
        M.save_tools(svc["name"], tools, source)
        do_map(svc["name"], tools, force=True)
        return 0
    if sub in ("map", "show", "apply"):
        p = parser(f"mcp {sub}")
        p.add_argument("service")
        if sub == "map":
            p.add_argument("--force", action="store_true")
        if sub == "apply":
            p.add_argument("--only", help="tools or commands to create, separated by commas")
        ns = p.parse_args(rest)
        svc = load_service(ns.service)
        if sub == "map":
            do_map(svc["name"], M.load_tools(svc["name"]), ns.force)
            return 0
        entries = read_json(M.map_path(svc["name"]))
        if entries is None:
            fail(f"no table: run `connect-tool mcp import {svc['name']} …` first")
        if sub == "show":
            print(M.map_table(entries))
            return 0
        for e in entries:
            if e["command"] in SUBS:
                e["command"] += "-tool"
        only = set(ns.only.split(",")) if ns.only else None
        created, skipped = M.apply_map(svc, entries, M.load_tools(svc["name"]), load_index(svc["name"]), only)
        save_service(svc)
        print(f"{len(created)} commands created: {', '.join(created) or '—'}")
        if skipped:
            print(f"Left aside (status other than ok): {', '.join(skipped)}")
        refresh_skill(svc)
        print(f"Try `connect-tool {svc['name']} <command> --help`, then a real read call.")
        return 0
    print(MCP_HELP)
    return 0


# ---------------------------------------------------------------- one service

def service_help(svc):
    name = svc["name"]
    var = svc.get("key_env")
    lines = [f"{svc.get('title') or name}  (connect-tool {name})", f"Base URL: {svc['base_url']}"]
    if var:
        lines.append(f"Key: {var} ({'found' if env(var) else 'missing'})")
    lines.append("\nCommands:" if svc["commands"] else "\nNo named command yet.")
    for c, cmd in sorted(svc["commands"].items()):
        lines.append(f"  {c:<22} {cut(cmd.get('help', ''), 90)}  [{cmd['method']} {cmd['path']}]")
    lines.append(f"\nAlso: ops [words], op <endpoint>, call METHOD path, cmd add|rm|show, verify. "
                 f"`connect-tool {name} <command> --help`: its options.")
    return "\n".join(lines)


def svc_ops(svc, rest):
    p = parser(f"{svc['name']} ops", "Search the endpoints of the spec (every word must match).")
    p.add_argument("words", nargs="*")
    p.add_argument("--method")
    p.add_argument("-n", type=int, default=40)
    ns = p.parse_args(rest)
    index = load_index(svc["name"]) or fail(f"no indexed spec: `connect-tool index {svc['name']} --spec …`")
    found = search_ops(index, ns.words, ns.method)
    for op in found[:ns.n]:
        print(f"{op['m']:<6} {op['p']}" + (f"  — {op['s']}" if op.get("s") else "")
              + (f"  [{op['id']}]" if op.get("id") else ""))
    if len(found) > ns.n:
        print(f"… {len(found) - ns.n} more: add words or -n")
    print(f"{len(found)} / {len(index['ops'])} endpoints")
    return 0


def svc_op(svc, rest):
    if not rest:
        fail(f"usage: connect-tool {svc['name']} op <operationId | METHOD path>")
    print(describe_op(find_op(load_index(svc["name"]), unmangle(" ".join(rest)))))
    return 0


def svc_call(svc, rest):
    p = parser(f"{svc['name']} call", "Call any endpoint.")
    p.add_argument("method")
    p.add_argument("path")
    add_common(p, with_form=True)
    ns = p.parse_args(rest)
    query = [(k, v) for k, _, v in (x.partition("=") for x in ns.qs)]
    headers = {k.strip(): v.strip() for k, _, v in (x.partition(":") for x in ns.set_header)}
    return send(svc, ns.method, unmangle(ns.path), query, load_body(ns.body), headers, ns, form=ns.form)


def svc_cmd(svc, rest):
    name = svc["name"]
    sub = rest[0] if rest else "list"
    if sub == "add":
        p = parser(f"{name} cmd add", "Create a named command from an endpoint.")
        p.add_argument("command")
        p.add_argument("--op", required=True, help="operationId, or \"METHOD path\"")
        p.add_argument("--only", help="optional arguments to keep, separated by commas")
        p.add_argument("--help-text", help="the command's help sentence")
        p.add_argument("--force", action="store_true")
        ns = p.parse_args(rest[1:])
        cname = slug(ns.command)
        if cname in SUBS:
            fail(f"\"{cname}\" is reserved: choose another name")
        if cname in svc["commands"] and not ns.force:
            fail(f"the command {cname} exists: --force replaces it")
        index = load_index(name)
        op_ref = unmangle(ns.op).strip()
        m = re.match(r"^(GET|POST|PUT|PATCH|DELETE)\s+(\S+)$", op_ref, re.I)
        if index:
            cmd = command_from_op(find_op(index, op_ref), set(ns.only.split(",")) if ns.only else None,
                                  ns.help_text)
        elif m:
            path = m.group(2)
            used = set()
            cmd = {"method": m.group(1).upper(), "path": path, "help": ns.help_text or "",
                   "args": [make_arg(k, "path", required=True, used=used) for k in re.findall(r"\{(\w+)\}", path)]}
        else:
            fail("without an indexed spec, give --op \"METHOD path\"")
        svc["commands"][cname] = cmd
        save_service(svc)
        print(f"Command {cname}: {cmd['method']} {cmd['path']}, {len(cmd['args'])} arguments. "
              f"`connect-tool {name} {cname} --help`")
        refresh_skill(svc)
        return 0
    if sub in ("rm", "show"):
        if len(rest) < 2 or rest[1] not in svc["commands"]:
            fail(f"unknown command. `connect-tool {name}` lists the commands")
        if sub == "show":
            print(json.dumps(svc["commands"][rest[1]], indent=2, ensure_ascii=False))
            return 0
        del svc["commands"][rest[1]]
        save_service(svc)
        print(f"Command {rest[1]} removed.")
        refresh_skill(svc)
        return 0
    print(service_help(svc))
    return 0


def svc_verify(svc, rest):
    ok, msg = run_verify(svc)
    print(f"{'✓' if ok else '—' if ok is None else '✗'} {msg}")
    return 0 if ok is not False else 1


def run_service(name, argv):
    svc = load_service(name)
    if svc.get("kind") == "cli":
        if argv[:1] == ["verify"]:
            return svc_verify(svc, argv[1:])
        exe = shutil.which(svc["cli"])
        if not exe:
            fail(f"CLI {svc['cli']} missing" + (f"; install: {svc['install']}" if svc.get("install") else ""))
        return subprocess.call([exe, *argv])
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(service_help(svc))
        return 0
    sub, rest = argv[0], argv[1:]
    handler = {"ops": svc_ops, "op": svc_op, "call": svc_call, "cmd": svc_cmd, "verify": svc_verify}.get(sub)
    if handler:
        return handler(svc, rest)
    cmd = svc["commands"].get(sub)
    if not cmd:
        fail(f"unknown command: {sub}. `connect-tool {name}` lists the commands; `call` reaches any endpoint.")
    ns = build_parser(name, sub, cmd).parse_args(rest)
    method, path, query, body, headers = build_request(cmd, values_from_namespace(cmd, ns), load_body(ns.body),
                                                       ns.qs, ns.set_header)
    return send(svc, method, path, query, body, headers, ns, form=cmd.get("ct") == "form")


TOP = {"list": cmd_list, "status": cmd_status, "keys": cmd_keys, "login": cmd_login, "add": cmd_add,
       "add-cli": cmd_add_cli, "remove": cmd_remove, "index": cmd_index, "skill": cmd_skill, "mcp": cmd_mcp,
       "run": cmd_run, "install": cmd_install}


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    argv = sys.argv[1:] if argv is None else argv
    try:
        if not argv or argv[0] in ("-h", "--help", "help"):
            print(HELP)
            if service_names():
                print("Services: " + ", ".join(service_names()))
            return 0
        if argv[0] in ("--version", "version"):
            print(VERSION)
            return 0
        handler = TOP.get(argv[0])
        return (handler(argv[1:]) if handler else run_service(argv[0], argv[1:])) or 0
    except ApiError as e:
        print(f"Error: {e}", file=sys.stderr)
        body = e.body if isinstance(e.body, str) else json.dumps(e.body, ensure_ascii=False, indent=2)
        print(cut(body, 4000), file=sys.stderr)
        return 1
    except Fail as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
