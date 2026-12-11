"""Calls from a Python script started with `connect-tool run script.py`.

    from connect_tool import service
    notion = service("notion")
    pages = notion.search(query="Roadmap")            # a named command (dashes become _)
    me = notion.request("GET", "users/me")            # any endpoint
"""
from __future__ import annotations

from .commands import build_request
from .core import load_service, request


class Service:
    def __init__(self, name, timeout=60):
        self.svc = load_service(name)
        self.timeout = timeout

    def request(self, method, path, query=None, body=None, headers=None, form=False):
        return request(self.svc, method, path, query, body, headers, timeout=self.timeout, form=form)

    def call(self, command, /, **kwargs):
        cmd = self.svc["commands"].get(command)
        if cmd is None:
            raise AttributeError(f"unknown command: {command}")
        values = {}
        for a in cmd.get("args", []):
            for k in (a["name"], a["name"].replace("-", "_"), a.get("key")):
                if k in kwargs:
                    values[a["name"]] = kwargs.pop(k)
                    break
        if kwargs:
            raise TypeError(f"unknown arguments for {command}: {', '.join(kwargs)}")
        method, path, query, body, headers = build_request(cmd, values)
        return request(self.svc, method, path, query, body, headers, timeout=self.timeout,
                       form=cmd.get("ct") == "form")

    def __getattr__(self, name):
        commands = self.__dict__.get("svc", {}).get("commands", {})
        for c in (name, name.replace("_", "-")):
            if c in commands:
                return lambda **kw: self.call(c, **kw)
        raise AttributeError(name)


def service(name, timeout=60):
    return Service(name, timeout)
