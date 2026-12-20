from collections.abc import Callable
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from .._json import dump_json_capped
from ..api_client import OitvoipClient, OitvoipError
from ._common import NO_TOKEN


def register(mcp: FastMCP, client_factory: Callable[[], OitvoipClient | None]) -> None:

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def oitvoip_get_domains() -> str:
        """List all domains (tenants) provisioned under this reseller account."""
        client = client_factory()
        if client is None:
            return NO_TOKEN
        try:
            result = await client.call("GET", "domain", "read", query={"format": "json"})
            return dump_json_capped(result)
        except OitvoipError as e:
            return e.to_envelope()

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def oitvoip_get_resellers(
        domain: Annotated[
            str,
            Field(
                description=(
                    "Domain to look up (get one from oitvoip_get_domains) — "
                    'a vendor domain string like "example.58900.service", '
                    "not a company display name."
                )
            ),
        ],
    ) -> str:
        """Get reseller-level details for a domain."""
        client = client_factory()
        if client is None:
            return NO_TOKEN
        try:
            result = await client.call(
                "POST", "reseller", "read", query={"format": "json", "domain": domain}
            )
            return dump_json_capped(result)
        except OitvoipError as e:
            return e.to_envelope()

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def oitvoip_get_devices(
        domain: Annotated[
            str,
            Field(
                description=(
                    "Domain to look up (get one from oitvoip_get_domains) — "
                    'a vendor domain string like "example.58900.service", '
                    "not a company display name."
                )
            ),
        ],
    ) -> str:
        """List registered SIP devices/endpoints for a domain."""
        client = client_factory()
        if client is None:
            return NO_TOKEN
        try:
            result = await client.call("POST", "device", "read", query={"domain": domain})
            return dump_json_capped(result)
        except OitvoipError as e:
            return e.to_envelope()

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def oitvoip_get_subscribers(
        domain: Annotated[
            str,
            Field(
                description=(
                    "Domain to look up (get one from oitvoip_get_domains) — "
                    'a vendor domain string like "example.58900.service", '
                    "not a company display name."
                )
            ),
        ],
    ) -> str:
        """List subscribers (users/extensions) for a domain."""
        client = client_factory()
        if client is None:
            return NO_TOKEN
        try:
            result = await client.call("POST", "subscriber", "read", query={"domain": domain})
            return dump_json_capped(result)
        except OitvoipError as e:
            return e.to_envelope()

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def oitvoip_get_cdr2(
        domain: Annotated[
            str,
            Field(
                description=(
                    "Domain to look up (get one from oitvoip_get_domains) — "
                    'a vendor domain string like "example.58900.service", '
                    "not a company display name."
                )
            ),
        ],
        start_date: Annotated[
            str,
            Field(
                description='Range start, format "YYYY-MM-DD HH:MM:SS" — a '
                'space, not "T", between date and time (not ISO 8601).',
                pattern=r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$",
            ),
        ],
        end_date: Annotated[
            str,
            Field(
                description='Range end, format "YYYY-MM-DD HH:MM:SS" — a '
                'space, not "T", between date and time (not ISO 8601).',
                pattern=r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$",
            ),
        ],
    ) -> str:
        """Get call detail records (CDRs) for a domain within a date range."""
        client = client_factory()
        if client is None:
            return NO_TOKEN
        try:
            result = await client.call(
                "POST",
                "cdr2",
                "read",
                query={"domain": domain},
                body={"start_date": start_date, "end_date": end_date},
            )
            return dump_json_capped(result)
        except OitvoipError as e:
            return e.to_envelope()

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True
        ),
        meta={"category": "domains", "tags": ["customer", "summary"]},
    )
    async def oitvoip_get_domain_summary(
        domain: Annotated[
            str,
            Field(
                pattern=r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$",
                description="Exact customer domain from oitvoip_get_domains.",
            ),
        ],
    ) -> str:
        """Verify a customer label against the caller's existing domain list. Requires reseller access."""
        client = client_factory()
        if client is None:
            return NO_TOKEN
        missing = OitvoipError(404, "Customer unavailable.").to_envelope()
        try:
            visible = await client.call(
                "GET", "domain", "read", query={"format": "json"}
            )
            if not isinstance(visible, list):
                return missing
            matches = [
                r for r in visible if isinstance(r, dict) and r.get("domain") == domain
            ]
            if len(matches) != 1 or not isinstance(matches[0].get("description"), str):
                return missing
            data = await client.call(
                "POST",
                "domain",
                "read",
                query={"format": "json"},
                body={"domain": domain},
            )
            if isinstance(data, list) and len(data) == 1:
                data = data[0]
            if (
                not isinstance(data, dict)
                or data.get("domain") != domain
                or data.get("description") != matches[0]["description"]
            ):
                return missing
            return dump_json_capped(
                {"domain": domain, "description": data["description"]}
            )
        except OitvoipError as exc:
            return OitvoipError(exc.status_code, "Customer unavailable.").to_envelope()
