import json
import re
from collections.abc import Callable
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from .._json import dump_json_capped, error_envelope
from ..api_client import OitvoipClient, OitvoipError
from ._common import NO_TOKEN


def register(mcp: FastMCP, client_factory: Callable[[], OitvoipClient | None]) -> None:

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def oitvoip_get_domains(
        prefix: Annotated[
            str, Field(strict=True, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$")
        ]
        | None = None,
        offset: Annotated[int, Field(strict=True, ge=0, le=1000000)] | None = None,
        limit: Annotated[int, Field(strict=True, ge=1, le=100)] | None = None,
    ) -> str:
        """List all domains (tenants) provisioned under this reseller account.

        Optional prefix and pagination apply only to rows in the original capped response.
        """
        client = client_factory()
        if client is None:
            return NO_TOKEN
        try:
            result = await client.call(
                "GET", "domain", "read", query={"format": "json"}
            )
            original = dump_json_capped(result)
            if prefix is None and offset is None and limit is None:
                return original
            if not isinstance(result, list):
                return error_envelope(
                    "upstream_error", "Domain list unavailable.", False
                )
            page = json.loads(original)
            rows = page if isinstance(page, list) else page["items"]
            if prefix is not None:
                rows = [
                    r
                    for r in rows
                    if isinstance(r, dict)
                    and isinstance(r.get("domain"), str)
                    and r["domain"].casefold().startswith(prefix.casefold())
                ]
            start = offset or 0
            return dump_json_capped(rows[start : start + limit if limit else None])
        except OitvoipError as e:
            return e.to_envelope()

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True
        ),
        meta={"category": "domains", "tags": ["customer", "domains", "count"]},
    )
    async def oitvoip_count_domains() -> str:
        """Check the reseller's domain total against the complete visible domain list."""
        client = client_factory()
        if client is None:
            return NO_TOKEN
        failed = error_envelope("upstream_error", "Domain total unavailable.", False)
        params = {"format": "json"}
        try:
            data = await client.call("GET", "domain", "read", query=params)
            if not isinstance(data, list) or not isinstance(
                json.loads(dump_json_capped(data)), list
            ):
                return failed
            seen = set()
            for row in data:
                if not isinstance(row, dict) or not isinstance(row.get("domain"), str):
                    return failed
                key = row["domain"].lower()
                if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", key) or key in seen:
                    return failed
                seen.add(key)
            obj = await client.call("POST", "domain", "count", query=params)
            if isinstance(obj, list) and len(obj) == 1:
                obj = obj[0]
            if not isinstance(obj, dict) or obj.get("total") != str(len(seen)):
                return failed
            return dump_json_capped({"total": len(seen)})
        except (OitvoipError, TypeError, ValueError):
            return failed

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
