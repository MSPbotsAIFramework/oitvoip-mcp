import json
from unittest.mock import AsyncMock, call
import pytest
from mcp.server.fastmcp import FastMCP
from oitvoip_mcp.tools import resources
from oitvoip_mcp.api_client import OitvoipError


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "ok",
        "wrapped",
        "zero",
        "duplicate",
        "capped",
        "wrong",
        "bool",
        "number",
        "error",
        "invalid",
    ],
)
async def test_domain_count(mode):
    page = [{"domain": "a.example", "hidden": "private"}, {"domain": "b.example"}]
    if mode == "duplicate":
        page[1]["domain"] = "A.EXAMPLE"
    if mode == "zero":
        page = []
    if mode == "capped":
        page[1]["hidden"] = "x" * 30000
    if mode == "invalid":
        page[1]["domain"] = False
    count = {
        "total": {"wrong": "3", "bool": True, "number": 2}.get(mode, str(len(page))),
        "hidden": "private",
    }
    client = AsyncMock()
    client.call.side_effect = [
        page,
        [count]
        if mode == "wrapped"
        else OitvoipError(403, "private")
        if mode == "error"
        else count,
    ]
    m = FastMCP("test")
    resources.register(m, lambda: client)
    result = str(await m.call_tool("oitvoip_count_domains", {}))
    assert "private" not in result
    assert ("Domain total unavailable" not in result) == (
        mode in ("ok", "wrapped", "zero")
    )
    expected = [call("GET", "domain", "read", query={"format": "json"})]
    if mode not in ("duplicate", "invalid", "capped"):
        expected.append(call("POST", "domain", "count", query={"format": "json"}))
    assert client.call.await_args_list == expected


@pytest.mark.asyncio
async def test_domain_filters():
    client = AsyncMock()
    client.call.return_value = [
        {"domain": "a"},
        {"domain": "ab"},
        {"domain": "hidden", "data": "z" * 30000},
    ]
    m = FastMCP("test")
    resources.register(m, lambda: client)

    async def invoke(**args):
        return json.loads((await m.call_tool("oitvoip_get_domains", args))[0][0].text)

    assert (await invoke())["truncated"] is True
    assert await invoke(prefix="A", limit=1, offset=1) == [{"domain": "ab"}]
    assert await invoke(prefix="hidden") == []
    assert await invoke(offset=2) == []
