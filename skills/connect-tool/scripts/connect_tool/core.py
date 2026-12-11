"""connect-tool core: folders, keys, services, HTTP requests and output."""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

VERSION = "0.1.0"
RESERVED = {"list", "status", "keys", "login", "add", "add-cli", "remove", "index", "skill", "mcp", "run",
            "install", "help", "version"}


class Fail(Exception):
    """An error explained to the user, without a Python traceback."""


class ApiError(Fail):
    def __init__(self, status, body, method, url):
        self.status, self.body = status, body
        super().__init__(f"HTTP {status} on {method} {url}")


def fail(msg):
    raise Fail(msg)


# ---------------------------------------------------------------- folders

def home():
    """Data folder: $CONNECT_TOOL_HOME, else ~/.config/connect-tool."""
    return Path(os.environ.get("CONNECT_TOOL_HOME") or Path.home() / ".config" / "connect-tool")


def services_dir():
    return home() / "services"


def specs_dir():
    return home() / "specs"


def mcp_dir():
    return home() / "mcp"


def trash_dir():
    return home() / "removed"


def env_file():
    return home() / ".env"


def slug(text):
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", str(text))
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def read_json(path, default=None):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- keys and settings

def env_file_values():
    out = {}
    path = env_file()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k.startswith("export "):
                k = k[7:].strip()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            out[k] = v
    return out


def env(name):
    """A variable's value: the environment first, then the connect-tool .env file."""
    if not name:
        return None
    return os.environ.get(name) or env_file_values().get(name)


def env_source(name):
    if os.environ.get(name):
        return "environment"
    return ".env" if env_file_values().get(name) else None


def set_env(name, value):
    path = env_file()
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    pat = re.compile(rf"\s*(export\s+)?{re.escape(name)}\s*=")
    lines = [line for line in lines if not pat.match(line)] + [f"{name}={value}"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# ---------------------------------------------------------------- services

def service_names():
    folder = services_dir()
    return sorted(p.stem for p in folder.glob("*.json")) if folder.exists() else []


def load_service(name):
    svc = read_json(services_dir() / f"{name}.json")
    if svc is None:
        fail(f"unknown service: {name}. `connect-tool list` shows the connected services.")
    svc.setdefault("commands", {})
    return svc


def save_service(svc):
    write_json(services_dir() / f"{svc['name']}.json", svc)


def load_index(name):
    return read_json(specs_dir() / f"{name}.json")


def setting_var(svc, name):
    spec = (svc.get("settings") or {}).get(name)
    return spec.get("env") if isinstance(spec, dict) else spec


def fill(template, svc, quote=True):
    """Replace the remaining {settings} (subdomain, workspace…) with their values."""
    def sub(m):
        name = m.group(1)
        var = setting_var(svc, name)
        value = env(var) if var else None
        if value is None:
            fail(f"missing value: {{{name}}}" + (f" (variable {var})" if var else ""))
        return urllib.parse.quote(value, safe="") if quote else value
    return re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", sub, template)


# ---------------------------------------------------------------- HTTP

def scalar(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def flatten_query(pairs):
    out = []
    for k, v in pairs:
        if v is None:
            continue
        if isinstance(v, (list, tuple)):
            out += [(k, scalar(x)) for x in v]
        else:
            out.append((k, scalar(v)))
    return out


def form_pairs(obj, prefix=""):
    """x-www-form-urlencoded body, with objects and arrays written the Stripe way: a[b][0]=c."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from form_pairs(v, f"{prefix}[{k}]" if prefix else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from form_pairs(v, f"{prefix}[{i}]")
    elif obj is not None:
        yield prefix, scalar(obj)


def apply_auth(svc, headers, query):
    auth = svc.get("auth") or {"type": "bearer"}
    kind = auth.get("type", "bearer")
    if kind == "none":
        return None
    var = svc.get("key_env")
    key = env(var)
    if not key:
        fail(f"missing key: {var}. The user adds the line `{var}=…` to {env_file()}, "
             f"or runs `connect-tool login {svc['name']}` in a terminal.")
    if kind == "bearer":
        headers["Authorization"] = f"Bearer {key}"
    elif kind == "header":
        headers[auth.get("name") or "Authorization"] = (auth.get("template") or "{key}").replace("{key}", key)
    elif kind == "query":
        query.append((auth.get("name") or "api_key", key))
    elif kind == "basic":
        pair = key if ":" in key else key + ":"
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
    else:
        fail(f"unknown authentication type: {kind}")
    return key


def decode(raw, ctype, status):
    if not raw:
        return {"status": status}
    text = raw.decode("utf-8", "replace")
    if "json" in ctype or text.lstrip()[:1] in "[{":
        try:
            return json.loads(text)
        except ValueError:
            pass
    return text


def base_url(svc):
    """<SERVICE>_BASE_URL overrides the base URL: self-hosted instance, local server, staging."""
    override = env(svc["name"].upper().replace("-", "_") + "_BASE_URL")
    return fill(override or svc["base_url"], svc, quote=False).rstrip("/")


def request(svc, method, path, query=None, body=None, headers=None, dry_run=False, timeout=60, form=False):
    method = method.upper()
    base = base_url(svc)
    path = fill(path or "", svc)
    url = base + ("/" + path.lstrip("/") if path else "")
    q = list(query.items()) if isinstance(query, dict) else list(query or [])
    h = {"Accept": "application/json", "User-Agent": f"connect-tool/{VERSION}"}
    h.update({k: fill(str(v), svc, quote=False) for k, v in (svc.get("headers") or {}).items()})
    try:
        key = apply_auth(svc, h, q)
    except Fail as e:
        if not dry_run:
            raise
        key, h["X-Note"] = None, str(e)
    h.update(headers or {})
    q = flatten_query(q)
    if q:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(q)
    data = None
    if body is not None and not (body == {} and method in ("GET", "DELETE", "HEAD")):
        if form:
            data = urllib.parse.urlencode(list(form_pairs(body))).encode()
            h.setdefault("Content-Type", "application/x-www-form-urlencoded")
        else:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            h.setdefault("Content-Type", "application/json")

    def mask(s):
        return s.replace(key, key[:4] + "…") if key else s

    if dry_run:
        lines = [f"{method} {mask(url)}"] + [f"{k}: {mask(v)}" for k, v in h.items()]
        if data:
            lines += ["", data.decode("utf-8")]
        return "\n".join(lines)
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return decode(res.read(), res.headers.get("Content-Type", ""), res.status)
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, decode(e.read(), e.headers.get("Content-Type", ""), e.code),
                       method, mask(url)) from None
    except urllib.error.URLError as e:
        fail(f"cannot reach {base}: {e.reason}")


# ---------------------------------------------------------------- output

def cut(data, n):
    if isinstance(data, str):
        return data if len(data) <= n else data[:n] + "…"
    if isinstance(data, list):
        return [cut(x, n) for x in data]
    if isinstance(data, dict):
        return {k: cut(v, n) for k, v in data.items()}
    return data


def _get(x, key):
    for part in key.split("/"):
        if isinstance(x, dict):
            x = x.get(part)
        elif isinstance(x, list) and part.lstrip("-").isdigit():
            i = int(part)
            x = x[i] if -len(x) <= i < len(x) else None
        else:
            return None
    return x


def _segments(path):
    segs, buf, depth = [], "", 0
    for ch in path:
        depth += (ch == "{") - (ch == "}")
        if ch == "." and depth == 0:
            segs.append(buf)
            buf = ""
        else:
            buf += ch
    segs.append(buf)
    return [s for s in segs if s]


def pick(data, path):
    """Dotted path: `*` walks a list, `{a,b/c}` keeps several keys (b/c = nested key)."""
    segs = _segments(path)

    def walk(x, i):
        if i == len(segs) or x is None:
            return x
        s = segs[i]
        if s == "*":
            items = x if isinstance(x, list) else list(x.values()) if isinstance(x, dict) else []
            return [walk(e, i + 1) for e in items]
        if s.startswith("{") and s.endswith("}"):
            return {k.strip(): walk(_get(x, k.strip()), i + 1) for k in s[1:-1].split(",")}
        return walk(_get(x, s), i + 1)

    return walk(data, 0)


def emit(data, picks=None, max_chars=None, out=None, raw=False):
    if picks:
        data = pick(data, picks[0]) if len(picks) == 1 else {p: pick(data, p) for p in picks}
    if max_chars:
        data = cut(data, max_chars)
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=None if raw else 2)
    if out:
        Path(out).write_text(text + "\n", encoding="utf-8")
        print(f"Written to {out} ({len(text)} characters).")
    else:
        print(text)
