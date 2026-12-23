import asyncio
import json
from typing import Any

import httpx

from ._json import error_envelope

_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=10.0, pool=5.0)
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_MAX_RETRIES = 3
_MAX_BACKOFF_SECONDS = 20.0

# One shared connection pool for the process lifetime. No credentials are
# ever stored on it: site/client_id/client_secret/username/password are
# passed per-call and used only to perform a fresh OAuth2 password-grant
# login for that call (see OitvoipClient.call below). The resulting bearer
# token is attached per-request via a header, not carried as client-level
# state (e.g. a cookie jar), so sharing this pool across tenants/requests is
# safe — it carries no tenant-identifying state (see server.py's
# contextvar-based credential isolation, which is what actually keeps
# tenants apart).
_http_client: httpx.AsyncClient | None = None


def _get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None:
        _http_client = httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False)
    return _http_client


# status_code -> (error code, retryable). status_code 0 means a network/
# connection-level failure (no response at all).
_STATUS_TO_CODE: dict[int, tuple[str, bool]] = {
    0: ("upstream_error", True),
    400: ("invalid_argument", False),
    401: ("unauthorized", False),
    403: ("unauthorized", False),
    404: ("not_found", False),
    422: ("invalid_argument", False),
    429: ("rate_limited", True),
}


def _classify(status_code: int) -> tuple[str, bool]:
    if status_code in _STATUS_TO_CODE:
        return _STATUS_TO_CODE[status_code]
    if status_code >= 500:
        return "upstream_error", True
    return "invalid_argument", False


class OitvoipError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(f"Oitvoip (NetSapiens) API error {status_code}: {message}")

    def to_envelope(self) -> str:
        code, retryable = _classify(self.status_code)
        return error_envelope(code, self.message, retryable)


class OitvoipClient:
    """Async httpx client wrapping the NetSapiens ns-api (Oitvoip's hosted
    VoIP/UCaaS platform runs on NetSapiens).

    Auth is a standard OAuth2 "password" grant:

      POST https://{site}/ns-api/oauth2/token/
        grant_type=password&client_id=...&client_secret=...&username=...&password=...
      -> {"access_token": "...", "expires_in": 3600, "token_type": "Bearer", ...}

    The resulting access_token is valid for 1 hour, but this client
    deliberately never caches it: every call() performs a fresh login and
    discards the token afterward, trading one extra HTTP round trip per
    call for full statelessness (matching the discipline used in
    logmein-mcp / covedataprotection-mcp). The token is never written to
    any module-level or global store, so concurrent requests from
    different tenants never observe each other's session.

    Reuses the module-level shared connection pool (see _get_http_client)
    across every request made through this instance, rather than opening a
    new connection per request.
    """

    def __init__(self, site: str, client_id: str, client_secret: str, username: str, password: str):
        self._site = site.rstrip("/")
        self._client_id = client_id
        self._client_secret = client_secret
        self._username = username
        self._password = password

    def _clean(self, params: dict | None) -> dict:
        if not params:
            return {}
        return {k: v for k, v in params.items() if v is not None}

    async def _login(self) -> str:
        client = _get_http_client()
        data = await self._request(
            client,
            "POST",
            f"https://{self._site}/ns-api/oauth2/token/",
            data={
                "grant_type": "password",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "username": self._username,
                "password": self._password,
            },
            context="oauth2/token",
        )
        access_token = data.get("access_token") if isinstance(data, dict) else None
        if not access_token:
            raise OitvoipError(401, "login did not return an access_token")
        return access_token

    async def call(
        self,
        method: str,
        object_name: str,
        action: str,
        query: dict | None = None,
        body: dict | None = None,
    ) -> Any:
        token = await self._login()
        client = _get_http_client()
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        query_params = {"object": object_name, "action": action, **self._clean(query)}
        return await self._request(
            client,
            method,
            f"https://{self._site}/ns-api/",
            headers=headers,
            params=query_params,
            data=self._clean(body),
            context=f"object={object_name}",
        )

    async def _request(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        *,
        headers: dict | None = None,
        params: dict | None = None,
        data: dict | None = None,
        context: str = "",
    ) -> Any:
        last_exc: Exception | None = None
        for attempt in range(_MAX_RETRIES + 1):
            try:
                resp = await client.request(method, url, headers=headers, params=params, data=data)
            except httpx.RequestError as e:
                last_exc = e
                if attempt < _MAX_RETRIES:
                    await asyncio.sleep(min(2**attempt, _MAX_BACKOFF_SECONDS))
                    continue
                raise OitvoipError(0, f"{e or type(e).__name__} ({context})") from e

            if resp.status_code in _RETRYABLE_STATUS and attempt < _MAX_RETRIES:
                await asyncio.sleep(self._retry_delay(resp, attempt))
                continue

            if resp.status_code >= 400:
                raise OitvoipError(resp.status_code, self._error_message(resp, context))
            return self._parse_body(resp)

        # Unreachable in practice (loop always returns or raises above), but
        # keeps type checkers happy and guards against future edits.
        if last_exc:
            raise OitvoipError(0, f"{last_exc}") from last_exc
        raise OitvoipError(0, "request failed with no response")

    def _retry_delay(self, resp: httpx.Response, attempt: int) -> float:
        retry_after = resp.headers.get("Retry-After")
        if retry_after:
            try:
                return min(float(retry_after), _MAX_BACKOFF_SECONDS)
            except ValueError:
                pass
        return min(2**attempt, _MAX_BACKOFF_SECONDS)

    def _parse_body(self, resp: httpx.Response) -> Any:
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError:
            return {"raw_response": resp.text}

    def _error_message(self, resp: httpx.Response, context: str) -> str:
        msg = resp.text
        warning = resp.headers.get("Warning", "")
        if warning:
            msg = f"{msg} (warning: {warning})"
        return f"{context}: {msg}" if context else msg


class GeneratedClient:
    """Adapter for spec-generated tools (tools/generated.py): NetSapiens API v2 under /ns-api/v2.

    Logs in like OitvoipClient.call (fresh OAuth2 password grant, token never stored). Only GET is retried
    (429/5xx/network); every other method is sent exactly once so a change can never run twice.
    """

    def __init__(self, client: OitvoipClient) -> None:
        self._c = client

    async def request(self, method: str, path: str, *, params=None, json_body=None, form_body=None, multipart_body=None,
                      content=None, content_type=None, headers=None, **_unused: Any) -> Any:
        if not path.startswith("/"):
            raise OitvoipError(400, "Invalid path")
        token = await self._c._login()  # noqa: SLF001 - same package
        http = _get_http_client()
        hdrs = {**(headers or {}), "Authorization": f"Bearer {token}", "Accept": "application/json"}
        url = f"https://{self._c._site}/ns-api/v2{path}"  # noqa: SLF001
        query = self._c._clean(params)  # noqa: SLF001
        if method == "GET" and json_body is None:
            return await self._c._request(http, "GET", url, headers=hdrs, params=query, context=f"v2 {path}")  # noqa: SLF001
        try:
            if multipart_body is not None:  # text-only multipart: every field is a plain form part
                files = {k: (None, v if isinstance(v, str) else json.dumps(v)) for k, v in multipart_body.items() if v is not None}
                resp = await http.request(method, url, headers=hdrs, params=query, files=files)
            elif form_body is not None:
                resp = await http.request(method, url, headers=hdrs, params=query, data=self._c._clean(form_body))  # noqa: SLF001
            elif content is not None:
                resp = await http.request(method, url, headers={**hdrs, "Content-Type": content_type or "text/plain"}, params=query, content=content)
            else:
                resp = await http.request(method, url, headers=hdrs, params=query, json=json_body)
        except httpx.RequestError as exc:
            err = OitvoipError(0, f"{type(exc).__name__} (v2 {path}). The change may have executed; check first.")
            err.refused = False
            raise err from exc
        st = resp.status_code
        if 300 <= st < 400:  # never followed: the change may already have run
            err = OitvoipError(st, f"The vendor answered with a redirect (not followed). The change may have executed; check first (v2 {path}).")
            err.refused = False
            raise err
        if st == 429:
            err = OitvoipError(st, f"Not executed: the vendor is rate limiting. Retry later (v2 {path}).")
            err.refused, err.retryable = True, True
            raise err
        if st >= 500 or st == 408:
            err = OitvoipError(st, f"The vendor failed after receiving the request. The change may have executed; check first (v2 {path}).")
            err.refused = False
            raise err
        if st >= 400:  # the vendor's own reason is passed on
            err = OitvoipError(st, self._c._error_message(resp, f"v2 {path}"))  # noqa: SLF001
            err.refused = True
            raise err
        if st == 200 and not resp.content and method in ("POST", "PUT", "PATCH", "DELETE"):  # a create that answers 200 with nothing: unknown outcome
            err = OitvoipError(st, f"The vendor answered 200 without any content. The change may have executed; check first (v2 {path}).")
            err.refused, err.retryable = False, False
            raise err
        return self._c._parse_body(resp)  # noqa: SLF001
