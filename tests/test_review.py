"""Review rules for the generated tools: what is registered, what is withheld, paging, and write handling."""
import json

import httpx
import pytest

from oitvoip_mcp.api_client import GeneratedClient, OitvoipClient, OitvoipError
from oitvoip_mcp.tools import generated as G
from oitvoip_mcp.tools import generated_ops as ops_mod
from oitvoip_mcp.tools.generated_ops import OPS
from oitvoip_mcp.tools.generated_review import DEMOTE, DROP_PARAMS, shape

from test_generated import FACTORY, FastMCP, _app, _args, _text, respx

BY = {o["name"]: o for o in OPS}
READS = [o for o in OPS if o["cls"] == "read"]
OLD = {"oitvoip_get_domains", "oitvoip_count_domains", "oitvoip_get_resellers", "oitvoip_get_devices",
       "oitvoip_get_subscribers", "oitvoip_get_cdr2", "oitvoip_get_domain_summary"}


def test_registered_reads_are_only_plain_reads():
    assert len(READS) == 142 - len(DEMOTE & {o["name"] for o in OPS})
    for name in DEMOTE:
        assert BY[name]["cls"] == "restricted_read", name
    assert not OLD & set(BY)


def test_demoted_names_exist():
    assert DEMOTE <= set(BY)


def test_no_read_offers_sort_order_or_free_query_parameters():
    for op in READS:
        assert not {p["py"].lower() for p in op["params"]} & DROP_PARAMS, op["name"]


def test_every_read_is_marked_untested():
    assert ops_mod.UNTESTED is True
    app = FastMCP("t")
    G.register(app, FACTORY, check_grant=lambda n: True)
    import asyncio
    tools = asyncio.run(app.list_tools()) if not hasattr(app, "_tool_manager") else app._tool_manager.list_tools()
    assert len(tools) == len(READS)
    for t in tools:
        assert "[not yet tested with a live account]" in t.description
        assert t.meta["requiresExplicitGrant"] is True


@pytest.mark.parametrize("key", [
    "password", "sip_password", "device-sip-registration-password", "voicemail_pin", "pin", "api_key", "apikey", "auth_token",
    "secret", "cost", "unit_price", "billing_rate", "custom_fields", "web_url", "link", "callback_uri", "user_email", "email",
    "transcription", "phone", "mobile", "cell", "username", "login", "user_name", "login_name", "phone_number", "homephone",
    "rate", "rates", "note", "notes", "description", "comment", "output", "request_body", "connection_string", "authorization",
    "webhook", "forward", "forward_number", "sip_contact", "e-mail", "mail", "partnerUrl", "mobilePhone",
    "userName", "loginName", "requestBody", "connectionString", "forwardNumber", "sipContact", "hourlyRate", "adminNote",
])
def test_withheld_keys_are_removed_at_any_depth(key):
    out = json.loads(G.render({"id": 1, "a": {key: "x", "b": [{key: "y", "keep": 1}]}, key: "z"}))
    assert out == {"id": 1, "a": {"b": [{"keep": 1}]}}


@pytest.mark.parametrize("key", ["bypass", "author", "domain", "user", "reseller", "last_update", "pinned_x", "cost_centre", "costCentre", "currency", "exchange_rate", "taxRate", "voicemail", "voicemail_enabled", "phonenumber", "feedback"])
def test_ordinary_keys_are_kept(key):
    assert json.loads(G.render({key: "v"})) == {key: "v"}


def test_withheld_name_value_pairs_hide_the_value():
    out = json.loads(G.render({"fields": [{"name": "sip_password", "value": "hunter2"}, {"name": "label", "value": "ok"}]}))
    assert "hunter2" not in json.dumps(out) and "ok" in json.dumps(out)


def _op_with(*names):
    return next(o for o in READS if {"limit", "offset"} <= {p["py"] for p in o["params"]} and all(
        n in {p["py"] for p in o["params"]} for n in names))


def _paged_app():
    app = FastMCP("t")
    G.register(app, FACTORY, check_grant=lambda n: True, shape=shape)
    return app


@pytest.mark.asyncio
async def test_list_is_paged_locally_and_says_how_to_continue():
    op = next(o for o in READS if o["path"] == "/domains/{domain}/phonenumbers")
    rows = [{"id": i} for i in range(120)]
    app = _paged_app()
    with respx.mock(assert_all_called=True) as mock:
        mock.route(method="GET", path="/ns-api/v2/domains/v1/phonenumbers").mock(return_value=httpx.Response(200, json=rows))
        first = json.loads(_text(await app.call_tool(op["name"], {"domain": "v1"})))
        second = json.loads(_text(await app.call_tool(op["name"], {"domain": "v1", "offset": 50, "limit": 10})))
        last = json.loads(_text(await app.call_tool(op["name"], {"domain": "v1", "offset": 110})))
    assert first["truncated"] and len(first["items"]) == 50 and "offset=50" in first["next"]
    assert [r["id"] for r in second["items"]] == list(range(50, 60)) and "offset=60" in second["next"]
    assert [r["id"] for r in last["items"]] == list(range(110, 120)) and "truncated" not in last


@pytest.mark.asyncio
async def test_local_paging_parameters_are_not_sent_upstream():
    op = next(o for o in READS if o["path"] == "/domains/{domain}/phonenumbers")
    app = _paged_app()
    with respx.mock(assert_all_called=True) as mock:
        r = mock.route(method="GET", path="/ns-api/v2/domains/v1/phonenumbers").mock(return_value=httpx.Response(200, json=[]))
        await app.call_tool(op["name"], {"domain": "v1", "offset": 3, "limit": 5})
    assert "offset" not in r.calls.last.request.url.params and "limit" not in r.calls.last.request.url.params


def test_upstream_start_paging_hint():
    op = BY["oitvoip_get_phonenumbers"]
    text = json.loads(shape(op, {"start": 100, "limit": 500}, [{"i": i} for i in range(80)]))
    assert text["truncated"] and "start=150" in text["next"]


def test_small_list_is_left_to_the_default_renderer():
    assert shape(BY["oitvoip_get_phonenumbers"], {}, [{"i": 1}]) is None


# --- writes (not registered today; the client is still exercised so they are safe when served) ---
def _client():
    return GeneratedClient(OitvoipClient("s.example.test", "c", "s", "u", "p"))


async def _write(status, **kw):
    with respx.mock(assert_all_called=False) as mock:
        mock.route(method="POST", path="/ns-api/oauth2/token/").mock(return_value=httpx.Response(200, json={"access_token": "t"}))
        r = mock.route(method="POST", path="/ns-api/v2/x").mock(return_value=httpx.Response(status, **kw))
        try:
            await _client().request("POST", "/x", json_body={"a": 1})
        except OitvoipError as exc:
            return exc, r
    return None, r


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500, 503, 302])
async def test_write_is_sent_once(status):
    exc, r = await _write(status, headers={"Location": "/y"} if status == 302 else {})
    assert exc is not None and r.call_count == 1


@pytest.mark.asyncio
async def test_write_429_is_not_executed_and_retryable():
    op = next(o for o in OPS if o["cls"] == "write")
    app = _app()
    with respx.mock(assert_all_called=False) as mock:
        mock.route(method=op["method"], path=None).mock(return_value=httpx.Response(429, json={"m": "slow"}))
        data = json.loads(_text(await app.call_tool(op["name"], _args(op))))
    assert data["error"]["retryable"] is True and "Not executed" in data["error"]["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [500, 502, 302])
async def test_write_with_unclear_result_says_check_first(status):
    op = next(o for o in OPS if o["cls"] == "write")
    app = _app()
    with respx.mock(assert_all_called=False) as mock:
        mock.route(method=op["method"], path=None).mock(return_value=httpx.Response(status, headers={"Location": "/z"}))
        data = json.loads(_text(await app.call_tool(op["name"], _args(op))))
    assert data["error"]["retryable"] is False and "Verify" in data["error"]["message"]


@pytest.mark.asyncio
async def test_write_4xx_shows_vendor_reason():
    op = next(o for o in OPS if o["cls"] == "write")
    app = _app()
    with respx.mock(assert_all_called=False) as mock:
        mock.route(method=op["method"], path=None).mock(return_value=httpx.Response(400, text="extension already exists"))
        data = json.loads(_text(await app.call_tool(op["name"], _args(op))))
    assert "extension already exists" in data["error"]["message"] and data["error"]["retryable"] is False


@pytest.mark.asyncio
async def test_redirect_is_not_followed():
    with respx.mock(assert_all_called=False) as mock:
        mock.route(method="POST", path="/ns-api/oauth2/token/").mock(return_value=httpx.Response(200, json={"access_token": "t"}))
        mock.route(method="POST", path="/ns-api/v2/x").mock(return_value=httpx.Response(307, headers={"Location": "/ns-api/v2/y"}))
        y = mock.route(method="POST", path="/ns-api/v2/y").mock(return_value=httpx.Response(200, json={}))
        with pytest.raises(OitvoipError):
            await _client().request("POST", "/x", json_body={})
    assert y.call_count == 0


# --- through the real server ---
from test_explicit import OPEN, rpc, tools  # noqa: E402,F401


def test_refusal_is_the_same_as_for_a_tool_that_does_not_exist(rpc):
    op = READS[0]
    a = rpc("tools/call", {"name": op["name"], "arguments": _args(op)})
    b = rpc("tools/call", {"name": op["name"] + "_nope", "arguments": _args(op)})
    assert a["isError"] and b["isError"]
    assert a["content"][0]["text"].replace(op["name"], "X") == b["content"][0]["text"].replace(op["name"] + "_nope", "X")
    assert not rpc.sent


def test_header_list_is_the_reads_only_and_under_1mb(rpc):
    listed = rpc("tools/list", headers=OPEN)
    assert len(json.dumps(listed)) < 1_000_000
    new = {t["name"] for t in listed["tools"]} - OLD
    assert new == {o["name"] for o in READS} - OLD
    for t in listed["tools"]:
        if t["name"] in new:
            assert "[not yet tested with a live account]" in t["description"]
            assert t["_meta"]["requiresExplicitGrant"] is True
    for name in DEMOTE:
        assert rpc("tools/call", {"name": name, "arguments": {}}, OPEN)["isError"]


def test_phone_is_withheld_but_cost_centre_and_tax_rates_stay():
    assert json.loads(G.render({"phone": "1", "user": "u"})) == {"user": "u"}
    assert json.loads(G.render({"tax_rate": 1, "exchangeRate": 2, "currency": "USD"})) == {"tax_rate": 1, "exchangeRate": 2, "currency": "USD"}


def test_withheld_pairs_by_camel_name_hide_the_value():
    out = json.dumps(G.render({"fields": [{"name": "phone", "value": "555"}, {"name": "forwardNumber", "value": "666"}]}))
    assert "555" not in out and "666" not in out


def test_demoted_in_round_two():
    for n in ("get_domains_domain_users_user_answerrules", "get_domains_users_answerrules", "get_smsblocks", "read_greetings",
              "read_moh_user", "get_config_definitions", "get_configurations_count", "get_domains_domain_users_user_vmailnag"):
        assert BY["oitvoip_" + n]["cls"] == "restricted_read", n


def test_dict_reply_with_long_list_says_how_to_continue():
    op = next(o for o in READS if o["path"] == "/domains/{domain}/phonenumbers")
    out = json.loads(shape(op, {}, {"total": 120, "rows": [{"i": i} for i in range(120)]}))
    assert out["truncated"] and len(out["rows"]) == 50 and out["total"] == 120 and "offset=50" in out["next"]
    out = json.loads(shape(op, {"offset": 100}, {"total": 120, "rows": [{"i": i} for i in range(120)]}))
    assert len(out["rows"]) == 20 and "truncated" not in out


def test_dict_reply_over_chars_says_to_narrow():
    op = next(o for o in READS if o["path"] == "/domains/{domain}/phonenumbers")
    out = json.loads(shape(op, {}, {f"k{i}": "x" * 500 for i in range(80)}))
    assert out["truncated"] and "narrow" in out["next"]


def test_nested_cut_list_is_flagged():
    op = next(o for o in READS if o["path"] == "/domains/{domain}/phonenumbers")
    out = json.loads(shape(op, {}, {"a": {"b": [{"i": i} for i in range(80)]}}))
    assert out["truncated"] and "narrow" in out["next"]


@pytest.mark.asyncio
async def test_upstream_limit_above_50_is_refused_before_any_request():
    op = BY["oitvoip_get_phonenumbers"]
    app = FastMCP("t")
    G.register(app, FACTORY, check_grant=lambda n: True, shape=shape, guard=__import__("oitvoip_mcp.tools.generated_review", fromlist=["guard"]).guard)
    with respx.mock(assert_all_called=False) as mock:
        r = mock.route(method="GET").mock(return_value=httpx.Response(200, json=[]))
        for bad in (51, 0, 1000):
            out = json.loads(_text(await app.call_tool(op["name"], {"limit": bad})))
            assert out["error"]["code"] == "invalid_argument"
        assert r.call_count == 0
        await app.call_tool(op["name"], {"limit": 50})
        assert r.call_count == 1
    assert "1-50" in next(p for p in op["params"] if p["py"] == "limit")["desc"]


@pytest.mark.asyncio
async def test_post_with_empty_200_may_have_executed_but_204_is_fine():
    exc, r = await _write(200)
    assert exc is not None and exc.refused is False and exc.retryable is False and "check first" in str(exc) and r.call_count == 1
    exc, _ = await _write(204)
    assert exc is None


_HY = ["api-key", "private-key", "public-key", "encryption-key", "license-key", "licence-key", "connection-string",
       "request-body", "automation-params", "report-access", "published-id", "custom-fields", "custom-field", "user-name",
       "sip-contact", "hourly-rate", "e-mail", "home-phone", "phone-number", "cost-price", "auth-token", "api-Key"]


@pytest.mark.parametrize("key", _HY)
def test_hyphenated_withheld_keys_are_removed(key):
    assert json.loads(G.render({"id": 1, key: "x", "n": [{key: "y", "keep": 1}]})) == {"id": 1, "n": [{"keep": 1}]}


@pytest.mark.parametrize("key", ["cost-centre", "tax-rate", "exchange-rate", "phonenumber", "last-update"])
def test_hyphenated_ordinary_keys_are_kept(key):
    assert json.loads(G.render({key: "v"})) == {key: "v"}


def test_full_upstream_page_gets_next_page_hint():
    op = BY["oitvoip_get_phonenumbers"]
    out = json.loads(shape(op, {"start": 10, "limit": 3}, [{"i": i} for i in range(3)]))
    assert "start=13" in out["next"] and out["count"] == 3
    assert shape(op, {"start": 10, "limit": 5}, [{"i": i} for i in range(3)]) is None


def _variants(term):
    words = term.split()
    return {"_".join(words), "-".join(words), " ".join(words), words[0] + "".join(w.title() for w in words[1:]),
            "".join(w.title() for w in words), "".join(words)}


_SPACED = ["api key", "auth code", "automation params", "call rate", "connection string", "custom field", "custom fields",
           "encryption key", "hourly rate", "license key", "private key", "published id", "rate plan", "rate table",
           "report access", "request body", "sip contact", "sms rate", "unit rate", "user name", "voicemail pin", "home phone"]


@pytest.mark.parametrize("term", _SPACED)
def test_drop_pattern_covers_every_key_spelling(term):
    pat = G.DROP_PATTERN
    for v in _variants(term):
        assert pat.search(v.lower()) and pat.search(v), (term, v)
    # separators at every depth through slim
    for v in _variants(term):
        out = G.slim({"keep": 1, v: "x", "n": [{v: "y", "ok": 2}]})
        assert out == {"keep": 1, "n": [{"ok": 2}]}, v


def test_pin_variants_dropped_and_lookalikes_kept():
    for k in ("pin", "VoicemailPin", "voicemailPin", "voicemail_pin", "voicemail-pin", "voicemail pin", "PIN"):
        assert G.DROP_PATTERN.search(k), k
    for k in ("spin", "footprint", "Spin", "mapping", "shipping_method", "cost_centre", "currency", "tax_rate", "exchange_rate"):
        assert not G.DROP_PATTERN.search(k), k


def test_content_reads_demoted():
    for n in ("get_domains_domain_autoattendants", "get_domains_domain_queuedcall_queue", "read_dialrules", "read_dialrule", "get_dialplans"):
        assert BY["oitvoip_" + n]["cls"] == "restricted_read", n


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_empty_200_write_is_unknown_outcome(method):
    for status, bad in ((200, True), (204, False)):
        with respx.mock(assert_all_called=False) as mock:
            mock.route(method="POST", path="/ns-api/oauth2/token/").mock(return_value=httpx.Response(200, json={"access_token": "t"}))
            r = mock.route(method=method, path="/ns-api/v2/x").mock(return_value=httpx.Response(status))
            exc = None
            try:
                await _client().request(method, "/x", json_body={"a": 1})
            except OitvoipError as e:
                exc = e
            assert r.call_count == 1
            if bad:
                assert exc is not None and exc.refused is False and exc.retryable is False and "check first" in str(exc)
            else:
                assert exc is None
