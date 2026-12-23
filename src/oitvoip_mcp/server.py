import contextvars
from collections.abc import Callable

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .api_client import OitvoipClient
from .config import Settings

# Per-request credential isolation via contextvars.
# GatewayTokenMiddleware sets this before the MCP handler runs.
# Python asyncio copies context per task, so concurrent SSE connections are isolated.
_gateway_creds_var: contextvars.ContextVar[tuple[str, str, str, str, str] | None] = (
    contextvars.ContextVar("oitvoip_gateway_creds", default=None)
)


def get_client_from_context(settings: Settings) -> OitvoipClient | None:
    """Resolve the active OitvoipClient for the current request context."""
    creds = _gateway_creds_var.get()
    if not creds:
        return None
    site, client_id, client_secret, username, password = creds
    return OitvoipClient(site, client_id, client_secret, username, password)


REQUIRED_HEADERS = [
    "X-Oitvoip-Site",
    "X-Oitvoip-Client-Id",
    "X-Oitvoip-Client-Secret",
    "X-Oitvoip-Username",
    "X-Oitvoip-Password",
]


class GatewayTokenMiddleware:
    """ASGI middleware.

    Reads X-Oitvoip-Site, X-Oitvoip-Client-Id, X-Oitvoip-Client-Secret,
    X-Oitvoip-Username, and X-Oitvoip-Password (all required) from request
    headers and stores them in the contextvar. Returns 401 if any is
    missing on /mcp requests.
    """

    def __init__(self, app: ASGIApp, settings: Settings):
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if not path.startswith("/mcp"):
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        site = request.headers.get("x-oitvoip-site")
        client_id = request.headers.get("x-oitvoip-client-id")
        client_secret = request.headers.get("x-oitvoip-client-secret")
        username = request.headers.get("x-oitvoip-username")
        password = request.headers.get("x-oitvoip-password")
        if not all([site, client_id, client_secret, username, password]):
            response = JSONResponse(
                {
                    "error": "Missing credentials",
                    "message": f"This server requires the {', '.join(REQUIRED_HEADERS)} headers",
                    "required_headers": REQUIRED_HEADERS,
                    "optional_headers": [],
                },
                status_code=401,
            )
            await response(scope, receive, send)
            return

        ctx_token = _gateway_creds_var.set((site, client_id, client_secret, username, password))
        try:
            await self.app(scope, receive, send)
        finally:
            _gateway_creds_var.reset(ctx_token)


def create_mcp_server(settings: Settings, check_grant=None) -> FastMCP:
    """Build the FastMCP server instance and register all Oitvoip tools."""
    # DNS-rebinding protection is a browser-oriented safeguard that rejects
    # non-localhost Host headers with 421. Disable it so the server works
    # correctly behind a reverse proxy or docker network.
    mcp = FastMCP(
        name="oitvoip-mcp",
        instructions=(
            "Oitvoip is a hosted VoIP/UCaaS reseller platform built on the "
            "NetSapiens PBX (ns-api). Data is organized as reseller -> domain "
            "(tenant) -> subscriber (user/extension) -> device (registered SIP "
            "endpoint), with call activity recorded as CDRs. Use "
            "oitvoip_get_domains to see which domains this reseller account has "
            "provisioned, oitvoip_get_resellers for reseller-level detail on one "
            "domain, oitvoip_get_subscribers to list a domain's users/"
            "extensions, oitvoip_get_devices to list its registered SIP "
            "devices, and oitvoip_get_cdr2 to pull call detail records for a "
            "domain within a date range. Typical flow: oitvoip_get_domains to "
            "find a domain, then oitvoip_get_subscribers/oitvoip_get_devices/"
            "oitvoip_get_cdr2 scoped to that domain. The six tools above are "
            "read-only queries. Further generated tools (read, sensitive read, write and delete) exist only when the "
            "caller opens them explicitly; without that they are neither listed nor callable. "
            "oitvoip_get_resellers and oitvoip_get_domains require "
            "reseller/domain-admin-scoped credentials — a subscriber-level "
            "account will get an unauthorized error from those two."
        ),
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        stateless_http=True,
        json_response=True,
    )

    client_factory: Callable[[], OitvoipClient | None] = lambda: get_client_from_context(settings)

    from .tools import resources

    resources.register(mcp, client_factory)

    from .api_client import GeneratedClient
    from .tools import generated
    from .tools.generated_review import guard, shape

    def generated_client():
        client = client_factory()
        return None if client is None else GeneratedClient(client)

    generated.register(mcp, generated_client, check_grant=check_grant, shape=shape, guard=guard)

    return mcp
