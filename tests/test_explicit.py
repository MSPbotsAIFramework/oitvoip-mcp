# Copyright 2026 MSPbots.ai
# SPDX-License-Identifier: Apache-2.0
"""Generated tools ship switched off: listed and run only for requests that carry the explicit header.

Everything is offline: httpx.AsyncClient.send is replaced, nothing reaches the vendor.
"""
import json

import httpx
import pytest
from starlette.testclient import TestClient

from oitvoip_mcp import __main__ as entry
from oitvoip_mcp.config import Settings
from oitvoip_mcp.server import create_mcp_server
from oitvoip_mcp.tools import explicit
from oitvoip_mcp.tools.generated import EXCLUDED, SERVED
from oitvoip_mcp.tools.generated_ops import OPS

OPEN = {explicit.HEADER: "1"}
CREDS = {
    "X-Oitvoip-Site": "s.example.test",
    "X-Oitvoip-Client-Id": "c",
    "X-Oitvoip-Client-Secret": "s",
    "X-Oitvoip-Username": "u",
    "X-Oitvoip-Password": "p",
}


def _result(response):
    if response.headers["content-type"].startswith("text/event-stream"):
        data = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
        return json.loads(data[-1])["result"]
    return response.json()["result"]


def _fake_send(sent):
    async def send(client, request, **kw):
        sent.append(request)
        if request.url.path.endswith("/oauth2/token/"):
            return httpx.Response(200, json={"access_token": "tok"}, request=request)
        return httpx.Response(200, json={"ok": True, "data": []}, request=request)

    return send


def _client(check_grant):
    settings = Settings()
    return TestClient(entry._build_http_app(create_mcp_server(settings, check_grant=check_grant), settings))


def _rpc(client, method, params=None, headers=None):
    r = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers={"Accept": "application/json, text/event-stream", **CREDS, **(headers or {})},
    )
    assert r.status_code == 200, r.text
    return _result(r)


@pytest.fixture
def rpc(monkeypatch):
    sent = []
    monkeypatch.setattr(httpx.AsyncClient, "send", _fake_send(sent))
    with _client(explicit.opened) as client:

        def call(method, params=None, headers=None):
            return _rpc(client, method, params, headers)

        call.sent = sent
        yield call


@pytest.fixture
def before(monkeypatch):
    """The same server as it was before the switch: built without check_grant."""
    monkeypatch.setattr(httpx.AsyncClient, "send", _fake_send([]))
    with _client(None) as client:
        yield {t["name"]: t for t in _rpc(client, "tools/list")["tools"]}


def tools(result):
    return {t["name"]: t for t in result["tools"]}


def _served(cls=None):
    return [op["name"] for op in OPS if (cls is None or op["cls"] == cls) and op["name"] not in EXCLUDED]


def _args(op):
    vals = {"string": "v1", "integer": 7, "number": 1.5, "boolean": True, "object": {}}
    args = {p["py"]: ([vals.get(p["item"], "v1")] if p["type"] == "array" else p["enum"][0] if p.get("enum") else vals.get(p["type"], "v1"))
            for p in op["params"] if p["req"]}
    if op.get("body") and op["body"].get("req"):
        args["body"] = {}
    return args


def test_listed_only_with_the_header(rpc, before):
    plain = tools(rpc("tools/list"))
    opened = tools(rpc("tools/list", headers=OPEN))
    assert plain == before  # without the header: exactly the tools there were before
    new = set(opened) - set(plain)
    assert new == set(_served()) and new
    assert {o["cls"] for o in OPS} == set(SERVED) == {"read", "restricted_read", "write", "high_risk"}
    assert all(opened[n]["_meta"][explicit.MARK] is True for n in new)
    assert {n: opened[n] for n in plain} == plain
    assert set(tools(rpc("tools/list"))) == set(plain)


def test_a_new_tool_is_refused_without_the_header(rpc):
    op = next(o for o in OPS if o["cls"] == "read")
    refused = rpc("tools/call", {"name": op["name"], "arguments": _args(op)})
    assert refused["isError"] and "Unknown tool" in refused["content"][0]["text"]
    assert not rpc.sent  # nothing went to the vendor


def test_a_new_tool_runs_with_the_header(rpc):
    op = next(o for o in OPS if o["cls"] == "read")
    result = rpc("tools/call", {"name": op["name"], "arguments": _args(op)}, OPEN)
    assert not result.get("isError"), result
    assert len([r for r in rpc.sent if not r.url.path.endswith("/oauth2/token/")]) == 1


@pytest.mark.parametrize("cls", ["write", "high_risk", "restricted_read"])
def test_every_class_needs_the_header_only(rpc, cls):
    names = _served(cls)
    assert names
    assert not set(names) & set(tools(rpc("tools/list")))
    assert set(names) <= set(tools(rpc("tools/list", headers=OPEN)))
    op = next(o for o in OPS if o["name"] in names)
    refused = rpc("tools/call", {"name": op["name"], "arguments": _args(op)})
    assert refused["isError"] and "Unknown tool" in refused["content"][0]["text"]
    assert not rpc.sent
    ok = rpc("tools/call", {"name": op["name"], "arguments": _args(op)}, OPEN)
    assert not ok.get("isError"), ok


def test_production_entry_passes_the_gate(monkeypatch):
    seen = {}

    def fake(settings, check_grant=None):
        seen["check_grant"] = check_grant
        return object()

    monkeypatch.setattr(entry, "create_mcp_server", fake)
    monkeypatch.setattr(entry, "_build_http_app", lambda mcp, settings: object())
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: None)
    entry.main()
    assert seen["check_grant"] is explicit.opened
