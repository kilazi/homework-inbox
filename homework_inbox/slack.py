"""Slack adapter. Calls only the read methods in READ_METHODS; anything else is refused before a request is made.
Posting a reply lives in post_reply() and is called only from send.approve_and_send().

Open threads, within HI_SLACK_DAYS:
- a DM or group DM whose last human message is not yours
- a channel message that @-mentions you with no later reply from you in its thread

Needs a user token (xoxp-...) with the scopes listed in the README; chat:write only if you turn sending on."""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

READ_METHODS = {"auth.test", "users.conversations", "conversations.history", "conversations.replies",
                "conversations.info", "users.info", "search.messages"}
ASK = re.compile(r"(\?|\b(can|could|would|will) you\b|\bplease\b|\blet me know\b|\blmk\b|\bneed (you|your)\b|"
                 r"\bany (update|news)\b|\bwaiting (on|for)\b|\bcheck\b|\breview\b|\bhelp\b|\bhop on\b|\basap\b)", re.I)
SKIP_SUBTYPES = {"channel_join", "channel_leave", "channel_topic", "channel_purpose", "channel_name", "bot_message",
                 "pinned_item", "group_join", "group_leave", "tombstone", "huddle_thread"}

_users = {}
_me = {}
_seen = {"ts": None}


class SlackError(RuntimeError):
    pass


class Unknown(RuntimeError):
    """The post may have gone out. Never retried automatically."""


def configured():
    return bool(config.SLACK_TOKEN)


def _call(method, params, timeout=25):
    data = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}).encode()
    req = urllib.request.Request("https://slack.com/api/" + method, data=data,
                                 headers={"Authorization": "Bearer " + config.SLACK_TOKEN})
    return urllib.request.urlopen(req, timeout=timeout)


def api(method, **params):
    if method not in READ_METHODS:
        raise SlackError("refusing non-read method %s" % method)
    for attempt in range(3):
        try:
            with _call(method, params) as r:
                d = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:
                time.sleep(min(int(e.headers.get("Retry-After", "3")), 10))
                continue
            raise SlackError("%s: HTTP %s" % (method, e.code))
        if d.get("ok"):
            return d
        if d.get("error") == "ratelimited" and attempt < 2:
            time.sleep(3)
            continue
        raise SlackError("%s: %s" % (method, d.get("error")))
    raise SlackError("%s: gave up after retries" % method)


def me():
    if not _me:
        d = api("auth.test")
        _me.update(user=d.get("user_id"), url=(d.get("url") or "").rstrip("/"), team=d.get("team_id"))
    return _me


def user(uid):
    if uid not in _users:
        try:
            u = api("users.info", user=uid).get("user") or {}
        except SlackError:
            u = {}
        p = u.get("profile") or {}
        _users[uid] = {"name": p.get("real_name") or u.get("real_name") or u.get("name") or uid,
                       "bot": bool(u.get("is_bot") or u.get("is_app_user")) or uid == "USLACKBOT"}
    return _users[uid]


def human(m):
    if not m or m.get("bot_id") or m.get("subtype") in SKIP_SUBTYPES:
        return False
    uid = m.get("user")
    return bool(uid) and not user(uid)["bot"]


def clean(t, n=6000):
    t = re.sub(r"<@([UW][A-Z0-9]+)(\|[^>]*)?>", lambda m: "@" + user(m.group(1))["name"], t or "")
    t = re.sub(r"<#[A-Z0-9]+\|([^>]*)>", r"#\1", t)
    t = re.sub(r"<(https?://[^|>]+)\|([^>]+)>", r"\2", t)
    t = re.sub(r"<(https?://[^>]+)>", r"\1", t)
    t = t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return t.strip()[:n]


def _link(cid, ts):
    return "%s/archives/%s/p%s" % (me()["url"], cid, ts.replace(".", ""))


def _row(cid, key, msgs, url, extra=None):
    """msgs: human messages oldest first. Returns the thread dict for its last message."""
    my = me()["user"]
    hist = [{"dir": "out" if m.get("user") == my else "in", "ts": float(m["ts"]),
             "sender": user(m.get("user"))["name"], "text": clean(m.get("text"))} for m in msgs]
    last = hist[-1]
    _seen["ts"] = max(_seen["ts"] or 0, last["ts"])
    row = {"channel": "slack", "thread_id": "slack:%s:%s" % (cid, key), "last_dir": last["dir"],
           "last_ts": last["ts"]}
    if last["dir"] != "in":
        return row
    n_in, first_in = 0, last["ts"]
    for h in reversed(hist):
        if h["dir"] != "in":
            break
        n_in, first_in = n_in + 1, h["ts"]
    row.update(who=msgs[-1].get("user"), name=last["sender"], last_text=" ".join(last["text"].split())[:300],
               first_in_ts=first_in, n_in=n_in, kind="ask" if ASK.search(last["text"]) else "fyi", url=url,
               history=hist[-15:], slack_channel=cid, slack_thread_ts=None if key == "dm" else key)
    row.update(extra or {})
    return row


def fetch():
    if not configured():
        raise RuntimeError("not set up: run `homework-inbox init` (Slack user token)")
    my = me()["user"]
    oldest = str(time.time() - config.SLACK_DAYS * 86400)
    rows = []
    convs = api("users.conversations", types="im,mpim", exclude_archived="true", limit=200).get("channels") or []
    for c in convs:
        if c.get("is_im") and (c.get("user") == my or user(c.get("user", ""))["bot"]):
            continue
        h = api("conversations.history", channel=c["id"], oldest=oldest, limit=30).get("messages") or []
        msgs = [m for m in reversed(h) if human(m)]
        if msgs:
            rows.append(_row(c["id"], "dm", msgs, _link(c["id"], msgs[-1]["ts"]),
                             {"group": "group DM" if c.get("is_mpim") else ""}))
    try:
        found = api("search.messages", query="<@%s>" % my, sort="timestamp", count=40).get("messages") or {}
    except SlackError:
        found = {}
    seen = set()
    for m in found.get("matches") or []:
        ch = (m.get("channel") or {})
        cid = ch.get("id")
        if not cid or cid.startswith("D") or float(m.get("ts", 0)) < float(oldest):
            continue
        root = m.get("thread_ts") or m["ts"]
        if (cid, root) in seen:
            continue
        seen.add((cid, root))
        rep = api("conversations.replies", channel=cid, ts=root, limit=100).get("messages") or []
        msgs = [x for x in rep if human(x)]
        if msgs:
            rows.append(_row(cid, root, msgs, m.get("permalink") or _link(cid, root),
                             {"group": "#" + (ch.get("name") or cid)}))
    return rows


def health():
    if not configured():
        return {"ok": False, "last_seen_ts": None, "note": "not set up"}
    return {"ok": True, "last_seen_ts": _seen["ts"], "note": ""}


def audience(cid):
    """conversations.info (read-only): name, kind and member count, so the confirm sheet names who reads it."""
    try:
        c = api("conversations.info", channel=cid, include_num_members="true").get("channel") or {}
    except SlackError:
        return None
    return {"name": c.get("name") or cid, "is_im": bool(c.get("is_im")), "is_mpim": bool(c.get("is_mpim")),
            "members": c.get("num_members")}


def post_reply(cid, text, thread_ts=None):
    """The one write call in this module. Only send.approve_and_send() calls it."""
    try:
        with _call("chat.postMessage", {"channel": cid, "text": text, "thread_ts": thread_ts}) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError("slack answered HTTP %s, nothing sent" % e.code)
    except urllib.error.URLError as e:
        if isinstance(e.reason, ConnectionRefusedError) or "Name or service" in str(e.reason) or "nodename" in str(e.reason):
            raise RuntimeError("slack not reached, nothing sent: %s" % e.reason)
        raise Unknown("outcome unknown (%s): check Slack before trying again" % e.reason)
    except Exception as e:
        raise Unknown("outcome unknown (%s): check Slack before trying again" % type(e).__name__)
    if not d.get("ok"):
        raise RuntimeError("slack: %s, nothing sent" % d.get("error"))
    return {"ts": d.get("ts"), "channel": d.get("channel")}
