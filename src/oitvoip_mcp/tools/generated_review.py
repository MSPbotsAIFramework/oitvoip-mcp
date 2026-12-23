"""Review decisions applied on top of the generated operation table (see generated_ops.py).

All four classes are served (SERVED in generated.py), each tool only for requests that ask for it (explicit.py).
A GET that returns secrets, free-form content, personal address-book data, infrastructure routing or event-delivery
settings, or that does work (text to speech, free-form queries), is restricted_read. Withheld keys are removed from
every response at every depth, and the parameters that could sort, select or filter on arbitrary data are not offered
on reads and restricted reads. Tools in SECRET (generated_notes.py) return a password / secret in plain text: their
description says so first, and only they skip the withholding rules (see shape).
"""
import re

SHORT = {
    "get_restore", "read_image", "read_template", "get_domains_domain_transcriptions", "read_greeting",
    "get_domains_domain_users_user_voices", "get_insight_label", "count_all_connections", "get_routes", "count_routes",
    "get_routecon_count", "get_routes_route_id_routecon", "get_domains_domain_users_user_video_conference",
    "get_domains_domain_contacts", "get_domains_domain_contacts_contact_id", "get_domains_domain_users_user_contacts",
    "get_domains_domain_users_user_contacts_contact_id", "get_domains_users_contacts",
    "get_addresses_for_domain", "get_address_using_address_id", "get_addresses_for_user", "get_address_endpoints_for_domain",
    "read_subscriptions", "read_subscriptions_domain", "read_subscription",
    "get_provisionable_servers", "get_provisionable_server", "get_deviceprofiles", "get_deviceprofiles_make_model",
    "get_holidays_country_year",
    "get_domains_domain_users_user_answerrules", "get_domains_domain_users_user_answerrules_count",
    "get_domains_domain_users_user_answerrules_timeframe", "get_domains_users_answerrules",
    "get_domains_domain_users_user_vmailnag", "get_domains_domain_number_filters",
    "get_domains_domain_users_user_number_filters", "get_domains_domain_smsblocks", "get_smsblocks",
    "get_domains_domain_users_user_autoattendants_prompt", "read_greetings", "read_moh_domain", "read_moh_user",
    "get_config_definitions", "get_config_definitions_config_name",
    "get_domains_domain_autoattendants", "get_domains_domain_queuedcall_queue",  # call-flow content / queued caller data
    "read_dialrules", "read_dialrule", "get_dialplans",  # dial plan rule content (patterns, targets)
    "get_configurations_count",  # its filters (hostname, user, config_name ...) would let a count infer withheld settings
}
DEMOTE = frozenset("oitvoip_" + n for n in SHORT)

# parameters of registered reads that could order, select or probe by arbitrary data
DROP_PARAMS = frozenset(("sort", "order", "query"))

_WITHHELD = (
    # secrets
    r"pass(word|wd|phrase|code)", r"pass", r"pwd", r"(?<!s)pin$", r"pin", r"otp", r"secret", r"token", r"api[_\s-]?key", r"credential", r"certificate",
    r"signature", r"bearer", r"oauth", r"auth", r"authoriz", r"auth[_\s-]?(code|key|user)", r"(private|public|encryption|licen[cs]e)[_\s-]?key",
    r"connection[_\s-]?string", r"jwt", r"psk", r"mfa", r"userpass",
    r"(^|[_\s-])keys?($|[_\s-])", r"(api|auth|authentication|access|host|private|public|secret|sip|licen[cs]e|encryption|ssh|signing|session|app|client|master)[_\s-]?keys?($|[_\s-])", r"authentication[_\s-]?key",
    r"(^|[_\s-])cert$", r"^cert($|[_\s-])",
    r"(access|auth|host|moderator|participant|pass|verification|security|pin|otp|activation|invite|join)[_\s-]?code$", r"^code$",
    # money (cost_centre, currency, exchange and tax rates stay)
    r"cost(?![_\s-]?cent)", r"price", r"margin", r"profit", r"revenue", r"budget", r"charge", r"billing", r"(^|[_\s-])fees?($|[_\s-])", r"fees?$",
    r"rate[_\s-]?(plan|table|card)", r"(?<!tax[_\s-])(?<!exchange[_\s-])(?<!tax)(?<!exchange)(^|[_\s-])rates?($|[_\s-])",
    r"(hourly|unit|call|sms|minute|per[_\s-]?minute)[_\s-]?rate",
    # custom fields, links, addresses of things
    r"custom[_\s-]?fields?", r"url$", r"^url", r"link", r"href", r"uri$", r"^uri", r"published[_\s-]?id", r"report[_\s-]?access",
    # request payloads, scripts, logs, output, free-form text
    r"request[_\s-]?body", r"^body$", r"automation[_\s-]?params", r"uri[_\s-]?params", r"^script$", r"^command", r"^log(s)?$", r"^trace$", r"stdout", r"stderr",
    r"output", r"^transcri", r"notes?$", r"^notes?", r"comment", r"description", r"webhook", r"forward", r"sip[_\s-]?contact",
    # personal contact data and identities
    r"(?<!voic)email", r"(^|[_\s-])e[-_\s]mail", r"mail", r"phone", r"mobile", r"cell", r"user[_\s-]?name", r"login",
)
# short words only count as a whole word of the key name
_WORD = {"pass", "pin", "auth", "otp", "mail", "cell", "phone"}
_WORDFORM = {"phone": r"((home|work|mobile|cell|personal|direct|user)[_\s-]?)?phone([_\s-](number|no))?"}
# phonenumber (a DID of the account) is business inventory and kept; phone, phone_number, homephone, mobile, cell are not
DROP_PATTERN = "(" + "|".join(
    (rf"(^|[_\s-]){_WORDFORM.get(w, w)}($|[_\s-])" if w in _WORD else w) for w in _WITHHELD
) + ")"
UNTESTED = True


def _local(py, desc, maximum=None):
    return {"py": py, "wire": py, "loc": "local", "req": False, "type": "integer", "item": None, "enum": None, "csv": False,
            "desc": desc, "local": True}


def _notes():
    try:
        from . import generated_notes as n
    except ImportError:
        return frozenset(), {}
    return frozenset(getattr(n, "SECRET", ())), dict(getattr(n, "CLS_FIX", {}))


def apply(ops):
    secret, cls_fix = _notes()
    for op in ops:
        if op["name"] in DEMOTE and op["cls"] == "read":
            op["cls"] = "restricted_read"
        if op["name"] in cls_fix:
            op["cls"] = cls_fix[op["name"]]
        is_secret = op["name"] in secret
        if is_secret:
            op["cls"] = "restricted_read" if op["method"] == "GET" else "high_risk"
        if op["cls"] not in ("read", "restricted_read"):
            continue
        if not is_secret:  # a secret tool shows everything, so its sort / query parameters leak nothing more
            op["params"] = [p for p in op["params"] if p["py"].lower() not in DROP_PARAMS]
        for p in op["params"]:
            if p["py"] == "limit" and not p.get("local"):
                p["desc"] = ((p.get("desc") or "") + " (1-50; larger values are refused)").strip()
        have = {p["py"] for p in op["params"]}
        extra = []
        if "limit" not in have:
            extra.append(_local("limit", "Rows to return from a list (1-50, default 50)"))
        if "offset" not in have and "start" not in have:
            extra.append(_local("offset", "Rows of a list to skip; use the offset named in a truncated reply to get the next page"))
        op["params"] = op["params"] + extra


async def guard(op, kw, client):
    """Refuse an upstream page size above 50 before any request is made."""
    import json

    from . import generated as g

    if any(p["py"] == "limit" and not p.get("local") for p in op["params"]) and kw.get("limit") is not None:
        try:
            ok = 1 <= int(kw["limit"]) <= g.MAX_ITEMS
        except (TypeError, ValueError):
            ok = False
        if not ok:
            return g.error_envelope("invalid_argument", f"limit must be between 1 and {g.MAX_ITEMS}; nothing was requested.")
    return None


def _nested_cut(o):
    if isinstance(o, dict):
        return "_truncated" in o or any(_nested_cut(v) for v in o.values())
    return isinstance(o, list) and any(_nested_cut(v) for v in o)


_NOPAGE = "Some nested lists were cut to 50 items and cannot be paged; narrow the request."


def _shape_dict(op, kw, data, g, sl):
    """A dict reply that holds a long list is paged on that list; any other oversized dict says to narrow the request."""
    import json

    have = {p["py"]: p for p in op["params"]}
    local_offset = have.get("offset", {}).get("local")
    local_limit = have.get("limit", {}).get("local")
    lists = {k: v for k, v in data.items() if isinstance(v, list)}
    key = max(lists, key=lambda k: len(lists[k])) if lists else None
    skip = max(int(kw.get("offset") or 0), 0) if local_offset and key else 0
    if key is not None and (len(lists[key]) > g.MAX_ITEMS or skip):
        rows = lists[key][skip:]
        n = min(min(max(int(kw.get("limit") or g.MAX_ITEMS), 1), g.MAX_ITEMS) if local_limit else g.MAX_ITEMS, len(rows))
        while True:
            out = sl({k: v for k, v in data.items() if k != key})
            out[key] = sl(rows[:n])
            text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
            if len(text) <= g.MAX_CHARS or n <= 1:
                break
            n = max(n // 2, 1)
        if n < len(rows):
            out["truncated"] = True
            out["next"] = (f"More rows of '{key}' remain: call again with offset={skip + n}." if local_offset
                           else f"{len(rows) - n} more rows of '{key}' were not returned; this tool cannot page, narrow the request.")
            return json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        return text if skip else None
    slimmed = sl(data)
    text = json.dumps(slimmed, ensure_ascii=False, separators=(",", ":"))
    if _nested_cut(slimmed) and len(text) <= g.MAX_CHARS:
        return json.dumps({"truncated": True, "next": _NOPAGE, "data": slimmed}, ensure_ascii=False, separators=(",", ":"))
    if len(text) > g.MAX_CHARS:
        return json.dumps({"truncated": True, "next": "The reply is too large and cannot be paged; narrow the request (a more specific path or filter).",
                           "partial": text[:g.MAX_CHARS]}, ensure_ascii=False)
    return None


def shape(op, kw, data):
    """Page a list reply and say how to get the next page; None leaves the rendering to generated.render."""
    from . import generated as g

    return _shape(op, kw, data, g, lambda v: g.slim(v, cap=op["name"] not in g.SECRET_TOOLS, strict=op["name"] not in g.SECRET_TOOLS))


def _shape(op, kw, data, g, sl):
    import json

    if isinstance(data, dict):
        return _shape_dict(op, kw, data, g, sl)
    if not isinstance(data, list):
        return None
    have = {p["py"]: p for p in op["params"]}
    local_limit = have.get("limit", {}).get("local")
    local_offset = have.get("offset", {}).get("local")
    size = min(max(int(kw.get("limit") or g.MAX_ITEMS), 1), g.MAX_ITEMS) if local_limit else g.MAX_ITEMS
    skip = max(int(kw.get("offset") or 0), 0) if local_offset else 0
    rows = data[skip:]
    n = min(size, len(rows))
    while True:
        out = {"items": sl(rows[:n]), "count": n}
        text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        if len(text) <= g.MAX_CHARS or n <= 1:
            break
        n = max(n // 2, 1)
    if n < len(rows):
        if local_offset:
            out["next"] = f"More rows remain: call again with offset={skip + n}."
        elif "start" in have:
            out["next"] = f"More rows remain: call again with start={int(kw.get('start') or 0) + n}."
        else:
            out["next"] = f"{len(rows) - n} more rows were not returned; this tool cannot page, narrow the request."
        out["truncated"] = True
        text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    elif _nested_cut(out["items"]):
        out["truncated"], out["next"] = True, _NOPAGE
        text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    elif (not local_limit and "start" in have and kw.get("limit") is not None and len(data) == int(kw["limit"]) > 0
          and skip == 0):
        out["truncated"] = False
        out["next"] = (f"Exactly {n} rows (a full page) returned; there may be more: call again with "
                       f"start={int(kw.get('start') or 0) + n}.")
        text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    elif skip == 0:
        return None
    return text


re.compile(DROP_PATTERN)  # fail at import if the pattern is broken
