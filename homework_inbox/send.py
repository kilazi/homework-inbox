"""THE ONLY SEND PATH. approve_and_send() is called by one place: POST /api/approve, after a tap on Approve and a
second tap on Send now in the confirm sheet. It defaults to dry_run=True, so any other caller only gets a preview.

send_mode(thread) says what the Approve button can do:
  "send"       the page may send it, and the confirm sheet shows exactly who will read it
  "copy_open"  no safe sender: the page copies the text and opens the thread in its own app"""
import time

from . import placeholders, store


class OutcomeUnknown(Exception):
    """The sender may have delivered it; the claim stays so nobody can send it again by accident."""


def send_mode(t, allow_send, demo=False):
    if not allow_send:
        return {"mode": "copy_open", "why": "sending is off (start with --allow-send to turn it on)"}
    ch = t.get("channel")
    if ch == "gmail":
        if "@" not in (t.get("who") or ""):
            return {"mode": "copy_open", "why": "no sender address"}
        cc = list(t.get("cc") or [])
        dest = "%s%s" % (t["who"], (" + cc " + ", ".join(cc)) if cc else "")
        return {"mode": "send", "via": "Gmail reply in thread", "to": t["who"], "cc": cc, "dest": dest}
    if ch == "slack":
        cid, ts = t.get("slack_channel") or t["thread_id"].split(":")[1], t.get("slack_thread_ts")
        if demo:
            return {"mode": "send", "via": "Slack (demo)", "to": cid, "thread_ts": ts,
                    "dest": "%s%s" % (t.get("group") or "DM with " + (t.get("name") or "?"), " (thread)" if ts else "")}
        from . import slack
        if cid.startswith("D"):
            dest = "DM with %s" % (t.get("name") or t.get("who"))
            return {"mode": "send", "via": "Slack DM", "to": cid, "thread_ts": None, "dest": dest}
        a = slack.audience(cid)
        if a is None:
            return {"mode": "copy_open", "why": "could not read who is in this conversation"}
        if a["is_mpim"]:
            dest = "group DM with %s people" % (a["members"] or "?")
        elif not ts:
            return {"mode": "copy_open", "why": "this would post to the whole channel, not a thread"}
        else:
            dest = "thread in #%s, %s members can read it" % (a["name"], a["members"] or "?")
        return {"mode": "send", "via": "Slack", "to": cid, "thread_ts": ts, "dest": dest}
    return {"mode": "copy_open", "why": "%s has no sender" % ch}


def approve_and_send(t, text, *, idem_key, allow_send, demo=False, dry_run=True, actor="page-tap"):
    """Send `text` on the thread's own channel. Returns {'ok', 'mode', 'dry_run', ...}. Never retries."""
    text = (text or "").strip()
    item_id = t["thread_id"]
    m = send_mode(t, allow_send, demo)
    if not text:
        return {"ok": False, "error": "empty text"}
    if placeholders.has(text):
        return {"ok": False, "error": "the text still has a blank to fill: %s" % ", ".join(placeholders.find(text)[:3])}
    if m["mode"] != "send":
        return {"ok": False, "mode": "copy_open", "error": m.get("why")}
    if dry_run:
        store.log_audit(item_id, t["channel"], m.get("dest"), text, True, True, m, actor)
        return {"ok": True, "mode": "send", "dry_run": True, "would_send": m}
    if not idem_key or not (8 <= len(idem_key) <= 80):
        return {"ok": False, "error": "idem_key required"}
    ok, why = store.claim(idem_key, item_id, text)
    if not ok:
        return {"ok": False, "error": why}
    try:
        if demo:
            res = {"demo": True, "note": "demo mode: written to the local audit log only", "at": time.time()}
        elif t["channel"] == "gmail":
            from . import gmail
            try:
                res = gmail.send_reply(t, text, m.get("cc") or [])
            except gmail.Unknown:
                raise OutcomeUnknown from None
        elif t["channel"] == "slack":
            from . import slack
            try:
                res = slack.post_reply(m["to"], text, m.get("thread_ts"))
            except slack.Unknown:
                raise OutcomeUnknown from None
        else:
            raise RuntimeError("no sender")
    except OutcomeUnknown:
        store.settle(idem_key, "unknown")      # stays blocked: a retry could send twice
        store.log_audit(item_id, t["channel"], m.get("dest"), text, False, False, {"unknown": True}, actor)
        return {"ok": False, "mode": "send", "error": "outcome unknown: check the thread before sending again"}
    except Exception as e:
        store.settle(idem_key, "failed")       # the sender said it did not send: a new confirm may try again
        store.log_audit(item_id, t["channel"], m.get("dest"), text, False, False, {"error": str(e)}, actor)
        return {"ok": False, "mode": "send", "error": str(e)[:300]}
    store.settle(idem_key, "sent")
    store.log_audit(item_id, t["channel"], m.get("dest"), text, False, True, res, actor)
    return {"ok": True, "mode": "send", "dry_run": False, "result": res}

