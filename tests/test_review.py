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

BY = {o["name"]: o for o in OPS if o["name"] not in G.EXCLUDED}
READS = [o for o in OPS if o["cls"] == "read"]
OLD = {"oitvoip_get_domains", "oitvoip_count_domains", "oitvoip_get_resellers", "oitvoip_get_devices",
       "oitvoip_get_subscribers", "oitvoip_get_cdr2", "oitvoip_get_domain_summary"}


def test_registered_reads_are_only_plain_reads():
    assert READS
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
    assert {t.name for t in tools} == set(BY)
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
    assert data["error"]["retryable"] is True and "Not carried out" in data["error"]["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [500, 502, 302])
async def test_write_with_unclear_result_says_check_first(status):
    op = next(o for o in OPS if o["cls"] == "write")
    app = _app()
    with respx.mock(assert_all_called=False) as mock:
        mock.route(method=op["method"], path=None).mock(return_value=httpx.Response(status, headers={"Location": "/z"}))
        data = json.loads(_text(await app.call_tool(op["name"], _args(op))))
    assert data["error"]["retryable"] is False and "may already have been carried out" in data["error"]["message"]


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


def test_header_list_has_every_class_and_is_under_1mb(rpc):
    listed = rpc("tools/list", headers=OPEN)
    assert len(json.dumps(listed)) < 1_000_000
    new = {t["name"] for t in listed["tools"]} - OLD
    assert new == set(BY) - OLD
    assert {BY[n]["cls"] for n in new} == {"read", "restricted_read", "write", "high_risk"}
    for t in listed["tools"]:
        if t["name"] in new:
            assert "[not yet tested with a live account]" in t["description"]
            assert t["_meta"]["requiresExplicitGrant"] is True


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


# --- all classes served, write-once, secret tools ---
from oitvoip_mcp.tools import generated_notes as N  # noqa: E402
from oitvoip_mcp.tools.generated import SECRET_NOTE  # noqa: E402

SECRET_OPS = [BY[n] for n in sorted(N.SECRET)]


def test_served_is_all_and_no_confirm_param():
    assert G.SERVED == ("read", "restricted_read", "write", "high_risk")
    import inspect

    for op in OPS:
        assert "confirm" not in {p["py"] for p in op["params"]}
    app = _app()
    for name in [o["name"] for o in OPS if o["cls"] in ("write", "high_risk")][:20]:
        assert "confirm" not in inspect.signature(app._tool_manager.get_tool(name).fn).parameters


def test_every_change_has_an_effect_and_deletes_say_if_undoable():
    for op in OPS:
        if op["cls"] in ("write", "high_risk") and op["name"] not in G.EXCLUDED:
            assert G.EFFECTS.get(op["name"]), op["name"]
    assert "oitvoip_delete" in G.EXCLUDED


@pytest.mark.asyncio
async def test_write_500_is_sent_once_and_may_have_executed():
    op = next(o for o in OPS if o["cls"] == "write" and o["name"] not in N.SECRET)
    app = _app()
    with respx.mock(assert_all_called=False) as mock:
        r = mock.route(method=op["method"], path=None).mock(return_value=httpx.Response(500, text="boom"))
        data = json.loads(_text(await app.call_tool(op["name"], _args(op))))
        n = r.call_count
    assert data["error"]["retryable"] is False and "may already have been carried out" in data["error"]["message"]
    assert n == 1


@pytest.mark.asyncio
async def test_write_429_is_sent_once_and_retryable():
    op = next(o for o in OPS if o["cls"] == "high_risk")
    app = _app()
    with respx.mock(assert_all_called=False) as mock:
        r = mock.route(method=op["method"], path=None).mock(return_value=httpx.Response(429))
        data = json.loads(_text(await app.call_tool(op["name"], _args(op))))
        n = r.call_count
    assert data["error"]["retryable"] is True and n == 1


@pytest.mark.asyncio
async def test_write_200_not_json_is_unknown_outcome():
    op = next(o for o in OPS if o["cls"] == "write" and o["name"] not in N.SECRET)
    app = _app()
    with respx.mock(assert_all_called=False) as mock:
        mock.route(method=op["method"], path=None).mock(return_value=httpx.Response(200, text="<html>ok</html>"))
        data = json.loads(_text(await app.call_tool(op["name"], _args(op))))
    assert data["error"]["retryable"] is False and "not JSON" in data["error"]["message"]


def test_secret_tools_are_restricted_or_high_risk_and_say_so_first():
    assert len(SECRET_OPS) > 50
    app = _app()
    for op in SECRET_OPS:
        assert op["cls"] == ("restricted_read" if op["method"] == "GET" else "high_risk"), op["name"]
        desc = app._tool_manager.get_tool(op["name"]).description
        assert desc.startswith("Returns a password / secret in plain text.") and desc.count(SECRET_NOTE) == 1
    assert {"oitvoip_get_jwt", "oitvoip_read_apikeys", "oitvoip_get_user", "oitvoip_create_device"} <= N.SECRET


@pytest.mark.asyncio
async def test_secret_is_only_in_its_own_tool_and_not_in_errors():
    body = {"id": 1, "voicemail_pin": "4321", "password": "hunter2", "api_key": "k-123", "name": "x"}
    sec = BY["oitvoip_get_user"]
    plain = next(o for o in OPS if o["cls"] in ("read", "restricted_read") and o["name"] not in N.SECRET and o["method"] == "GET"
                 and not o["path"].count("{") and o["name"] not in DEMOTE)
    app = _paged_app()
    with respx.mock(assert_all_called=False) as mock:
        mock.route(method="GET", path=None).mock(return_value=httpx.Response(200, json=body))
        own = _text(await app.call_tool(sec["name"], _args(sec)))
        other = _text(await app.call_tool(plain["name"], _args(plain)))
        for k in ("4321", "hunter2", "k-123"):
            assert k in own and k not in other
        mock.routes.clear()
        mock.route(method="PUT", path=None).mock(return_value=httpx.Response(400, text="bad value hunter2-pass"))
        up = BY["oitvoip_update_user"]
        err = _text(await app.call_tool(up["name"], {**_args(up), "body": {"password": "hunter2-pass"}}))
    assert "hunter2-pass" not in err and "redacted" in err


def test_restricted_reads_get_local_paging_and_secret_tools_keep_their_query_params():
    rr = next(o for o in OPS if o["cls"] == "restricted_read" and o["name"] not in N.SECRET and o["path"].endswith("s"))
    assert {"limit", "offset"} <= {p["py"] for p in rr["params"]} or any(p["py"] == "start" for p in rr["params"])
    for op in OPS:
        if op["cls"] in ("read", "restricted_read") and op["name"] not in N.SECRET:
            assert not {p["py"].lower() for p in op["params"]} & DROP_PARAMS, op["name"]


# --- vendor-reply and path redaction, key coverage ---
_SAMPLE = ["authentication-key", "key", "code", "accesscode", "access-code", "host_key", "jwt", "moderator-code",
           "participant_code", "host_code", "mfa", "psk", "cert", "userpass"]


def test_sample_secret_keys_stripped_from_normal_tool_but_shown_by_secret_tool():
    body = {"domain": "d", "user": "u", "id": 7, **{k: "SECRETVAL" for k in _SAMPLE}}
    out = json.loads(G.render(body))
    assert out == {"domain": "d", "user": "u", "id": 7}
    op = BY["oitvoip_get_user"]
    assert op["name"] in __import__("oitvoip_mcp.tools.generated_notes", fromlist=["SECRET"]).SECRET
    shown = json.loads(shape(op, {}, body) or G.render(body, strict=False, cap=False))
    assert all(shown[k] == "SECRETVAL" for k in _SAMPLE)


@pytest.mark.parametrize("key", ["area-code", "country-code", "status-code", "error-code", "http_code", "keyboard", "domain", "user", "id",
                                 "hotkey", "monkey", "turkey", "dial-code", "dial_code", "dialcode", "zip_code", "postal-code"])
def test_code_like_but_harmless_keys_stay(key):
    assert json.loads(G.render({key: "v"})) == {key: "v"}


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 422, 500])
async def test_vendor_error_body_secrets_are_masked_and_truncated(status):
    body = json.dumps({"message": "bad", "password": "hunter2", "apiKey": "abc123", "pin": 4321, "status_code": 400}) + " x" * 500
    exc, _ = await _write(status, text=body)
    msg = str(exc)
    assert "hunter2" not in msg and "abc123" not in msg and "4321" not in msg and len(msg) < 600
    if status < 500:
        assert "bad" in msg and "status_code" in msg


@pytest.mark.asyncio
async def test_read_error_body_secrets_are_masked():
    with respx.mock(assert_all_called=False) as mock:
        mock.route(method="POST", path="/ns-api/oauth2/token/").mock(return_value=httpx.Response(200, json={"access_token": "t"}))
        mock.route(method="GET", path="/ns-api/v2/x").mock(return_value=httpx.Response(403, json={"token": "tok-999", "reason": "no"}))
        with pytest.raises(OitvoipError) as e:
            await _client().request("GET", "/x")
    assert "tok-999" not in str(e.value) and "no" in str(e.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("path,secret", [("/jwt/JTI-SECRET-1", "JTI-SECRET-1"), ("/apikeys/KEYID-77", "KEYID-77"),
                                         ("/domains/d/users/u/email/verify/TOK-ABC", "TOK-ABC")])
async def test_secret_path_values_are_not_echoed(path, secret):
    for st in (400, 500, 429, 302):
        with respx.mock(assert_all_called=False) as mock:
            mock.route(method="POST", path="/ns-api/oauth2/token/").mock(return_value=httpx.Response(200, json={"access_token": "t"}))
            mock.route(method="DELETE").mock(return_value=httpx.Response(st, text=f"no such {secret}"))
            with pytest.raises(OitvoipError) as e:
                await _client().request("DELETE", path)
        assert secret not in str(e.value)


@pytest.mark.asyncio
async def test_request_echo_redacted_longest_first_and_short_values():
    with respx.mock(assert_all_called=False) as mock:
        mock.route(method="POST", path="/ns-api/oauth2/token/").mock(return_value=httpx.Response(200, json={"access_token": "t"}))
        mock.route(method="POST", path="/ns-api/v2/x").mock(return_value=httpx.Response(400, text="bad abc12345 and 12 and abc"))
        with pytest.raises(OitvoipError) as e:
            await _client().request("POST", "/x", json_body={"voicemail_pin": "12", "hostcode": "abc", "sip_cred": "abc12345"})
    assert str(e.value).count("abc") == 0 and "12" not in str(e.value).split("error 400:")[1]


@pytest.mark.asyncio
async def test_post_with_200_null_is_unknown_and_201_202_empty_are_ok():
    exc, _ = await _write(200, text="null")
    assert exc is not None and exc.refused is False
    for st in (201, 202, 204):
        exc, _ = await _write(st)
        assert exc is None


def test_revoke_my_jwt_effects_say_irreversible():
    from oitvoip_mcp.tools import generated_notes as n
    assert "cannot be undone" in n.EFFECTS["oitvoip_revoke_my_jwt"]


@pytest.mark.parametrize("key", ["api_key", "apiKey", "ssh-key", "sessionkey", "host_key", "master_key", "client_key", "access_code",
                                 "accesscode", "invite-code", "joinCode", "pass_code", "verification_code", "otp_code", "security code"])
def test_key_and_code_names_with_a_secret_qualifier_are_hidden(key):
    assert json.loads(G.render({"id": 1, key: "v"})) == {"id": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("style", ["raw", "json", "json_ascii", "url", "plus"])
async def test_request_password_echo_fully_redacted_in_every_encoding(style):
    import urllib.parse as up
    pw = 'p"w\\d-\u00e9&x y/z'
    echo = {"raw": pw, "json": json.dumps(pw, ensure_ascii=False)[1:-1], "json_ascii": json.dumps(pw)[1:-1],
            "url": up.quote(pw, safe=""), "plus": up.quote_plus(pw)}[style]
    with respx.mock(assert_all_called=False) as mock:
        mock.route(method="POST", path="/ns-api/oauth2/token/").mock(return_value=httpx.Response(200, json={"access_token": "t"}))
        mock.route(method="POST", path="/ns-api/v2/x").mock(
            return_value=httpx.Response(400, text=f'bad password={echo}&tail=1 {{"password":"{echo}"}} again {echo}'))
        with pytest.raises(OitvoipError) as e:
            await _client().request("POST", "/x", json_body={"password": pw})
    msg = str(e.value)
    for frag in ("w\\d", "x y", "y/z", "x%20y", "x+y", "\u00e9", "\u00e9".encode().decode(), "&x"):
        assert frag not in msg, (frag, msg)
    assert "bad" in msg


def test_login_credentials_are_redacted_from_login_errors():
    c = GeneratedClient(OitvoipClient("s.example.test", "cid", "sekret-val", "user", "pa ss&word"))
    msg = c._redact("invalid client_secret sekret-val or pa ss&word / pa%20ss%26word", [], "/x")
    assert "sekret-val" not in msg and "pa ss" not in msg and "word" not in msg and "pa%20" not in msg


@pytest.mark.parametrize("kw,rows", [({}, 60), ({"offset": 1}, 3)])
def test_paged_dict_reply_still_drops_withheld_top_level_keys(kw, rows):
    op = next(o for o in READS if o["path"] == "/domains/{domain}/phonenumbers")
    data = {"domain": "d1", "email-send-smtp-password": "PWMARK", "phone": "555", "rows": [{"i": i} for i in range(rows)]}
    text = shape(op, dict(kw), data)
    assert "PWMARK" not in text and "555" not in text and "smtp-password" not in text
    assert json.loads(text)["domain"] == "d1"
