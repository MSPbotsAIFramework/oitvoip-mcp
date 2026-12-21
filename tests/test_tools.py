"""tools/list snapshot + error-envelope mapping tests.

No network calls: tool enumeration goes through FastMCP's in-process
list_tools(), and the error-code mapping is tested directly against
OitvoipError, independent of any real HTTP request.
"""

import pytest

from oitvoip_mcp.api_client import OitvoipError
from oitvoip_mcp.config import Settings
from oitvoip_mcp.server import create_mcp_server

EXPECTED_TOOLS = {
    "oitvoip_get_domains": set(),
    "oitvoip_count_domains": set(),
    "oitvoip_get_domain_summary": {"domain"},
    "oitvoip_get_resellers": {"domain"},
    "oitvoip_get_devices": {"domain"},
    "oitvoip_get_subscribers": {"domain"},
    "oitvoip_get_cdr2": {"domain", "start_date", "end_date"},
}


@pytest.mark.asyncio
async def test_tools_list_snapshot():
    mcp = create_mcp_server(Settings())
    tools = await mcp.list_tools()
    names = {t.name for t in tools}
    assert names == set(EXPECTED_TOOLS), f"unexpected tool set: {names}"

    by_name = {t.name: t for t in tools}
    for name, expected_required in EXPECTED_TOOLS.items():
        tool = by_name[name]
        required = set(tool.inputSchema.get("required", []))
        assert required == expected_required, f"{name}: required={required}"
        assert tool.annotations is not None and tool.annotations.readOnlyHint is True
        assert len(tool.description or "") <= 500, f"{name}: description too long"
        first_line = (tool.description or "").strip().splitlines()[0]
        assert len(first_line) <= 100, f"{name}: first line too long: {first_line!r}"


@pytest.mark.asyncio
async def test_service_instructions_present_and_bounded():
    mcp = create_mcp_server(Settings())
    assert mcp.instructions
    assert len(mcp.instructions) <= 1500


@pytest.mark.parametrize(
    "status_code,expected_code,expected_retryable",
    [
        (0, "upstream_error", True),
        (400, "invalid_argument", False),
        (401, "unauthorized", False),
        (403, "unauthorized", False),
        (404, "not_found", False),
        (422, "invalid_argument", False),
        (429, "rate_limited", True),
        (500, "upstream_error", True),
        (503, "upstream_error", True),
    ],
)
def test_error_envelope_mapping(status_code, expected_code, expected_retryable):
    import json

    err = OitvoipError(status_code, "boom")
    envelope = json.loads(err.to_envelope())
    assert envelope["error"]["code"] == expected_code
    assert envelope["error"]["retryable"] is expected_retryable
    assert envelope["error"]["message"] == "boom"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["ok", "wrapped", "missing", "renamed", "different", "denied"]
)
async def test_customer_description(mode):
    import json
    from unittest.mock import AsyncMock

    from mcp.server.fastmcp import FastMCP

    from oitvoip_mcp.tools.resources import register

    mcp = FastMCP("test")
    client = AsyncMock()
    register(mcp, lambda: client)
    domain = "fixture.invalid"
    row = {"domain": domain, "description": "Example", "extra": "omit"}
    detail = {**row}
    if mode == "renamed":
        detail["description"] = "Other"
    if mode == "different":
        detail["domain"] = "other.invalid"
    page = (
        OitvoipError(401, "omit")
        if mode == "denied"
        else []
        if mode == "missing"
        else [row]
    )
    client.call.side_effect = [page, [detail] if mode == "wrapped" else detail]
    content, _ = await mcp.call_tool("oitvoip_get_domain_summary", {"domain": domain})
    result = json.loads(content[0].text)
    if mode in {"ok", "wrapped"}:
        assert result == {"domain": domain, "description": "Example"}
        client.call.assert_awaited_with(
            "POST", "domain", "read", query={"format": "json"}, body={"domain": domain}
        )
    else:
        assert "error" in result and "omit" not in str(result)
    assert client.call.await_count == (1 if mode in {"missing", "denied"} else 2)
