"""Smoke test: runs the real server on made-up data and checks every send guard. No network, no accounts.
Run: python3 tests/smoke.py"""
import json
import os
import shlex
import sys
import tempfile
import threading
import urllib.error
import urllib.request

os.environ["HI_HOME"] = tempfile.mkdtemp(prefix="hi-smoke-")
for k in ("ANTHROPIC_API_KEY", "HI_LLM_CMD", "HI_TOKEN", "HI_GMAIL_USER", "HI_SLACK_TOKEN"):
    os.environ.pop(k, None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from homework_inbox import config, dig, placeholders, send, server, slack  # noqa: E402

FAILS = []


def check(name, cond):
    print(("ok   " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def start(allow_send):
    engine, httpd = server.serve("127.0.0.1", 0, demo=True, allow_send=allow_send, start=False)
    for name, mod in engine.channels:
        engine.scan_once(name, mod)
    engine.pool.shutdown(wait=True)
    engine.pool = __import__("concurrent.futures").futures.ThreadPoolExecutor(1)
    engine.publish(kick=False)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return engine, httpd, "http://127.0.0.1:%d" % httpd.server_address[1]


def req(base, path, body=None, headers=None, origin=True):
    h = dict(headers or {})
    if origin:
        h["Origin"] = base
    data = json.dumps(body).encode() if body is not None else None
    if data:
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(base + path, data=data, headers=h, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


CONFIRM = {"X-HI-Confirm": server.CONFIRM_SEND}

# ---- page and ranking
engine, httpd, base = start(allow_send=True)
code, page = req(base, "/")
check("page serves", code == 200 and "homework-inbox" in page)
st = json.loads(req(base, "/api/state")[1])
prios = [i["prio"] for i in st["items"]]
check("queue sorted by priority", prios == sorted(prios, reverse=True) and len(prios) == 3)
check("thank-you note goes to FYI", [i["name"] for i in st["fyi"]] == ["Ana"])
top = st["items"][0]
check("top card has homework and a draft", top["found"] and top["draft"] and top["question"])
check("gmail card shows the cc in the audience", "cc" in (top["send"]["dest"] or ""))

good = {"item_id": top["id"], "final_text": top["draft"], "confirm": True, "dest": top["send"]["dest"],
        "idem_key": "key-000001"}

# ---- send guards
check("no confirm header -> 400", req(base, "/api/approve", good)[0] == 400)
check("no origin -> 403", req(base, "/api/approve", good, CONFIRM, origin=False)[0] == 403)
check("foreign origin -> 403", req(base, "/api/approve", good, dict(CONFIRM, Origin="http://evil.example"), origin=False)[0] == 403)
check("confirm=false -> 400", req(base, "/api/approve", dict(good, confirm=False), CONFIRM)[0] == 400)
check("changed audience -> 409", req(base, "/api/approve", dict(good, dest="someone else"), CONFIRM)[0] == 409)
check("unknown item -> 404", req(base, "/api/approve", dict(good, item_id="gmail:nope"), CONFIRM)[0] == 404)
check("blank in text -> refused", req(base, "/api/approve", dict(good, final_text="see [link]", idem_key="key-000009"), CONFIRM)[0] == 502)
check("missing idem key -> refused", req(base, "/api/approve", dict(good, idem_key=""), CONFIRM)[0] == 502)
code, body = req(base, "/api/approve", good, CONFIRM)
check("full confirm sends once (demo sender)", code == 200 and json.loads(body)["ok"])
check("same confirm reused -> refused", req(base, "/api/approve", good, CONFIRM)[0] == 502)
check("same text, new confirm -> refused", req(base, "/api/approve", dict(good, idem_key="key-000002"), CONFIRM)[0] == 502)
check("card stays until the reply is seen", any(i["id"] == top["id"] for i in json.loads(req(base, "/api/state")[1])["items"]))
try:
    urllib.request.urlopen(urllib.request.Request(base + "/api/approve", method="OPTIONS"), timeout=5)
    check("cross-origin preflight -> 405", False)
except urllib.error.HTTPError as e:
    check("cross-origin preflight -> 405", e.code == 405)
httpd.shutdown()

# ---- sending off by default
engine2, httpd2, base2 = start(allow_send=False)
st2 = json.loads(req(base2, "/api/state")[1])
t2 = st2["items"][1]
check("without --allow-send every card is copy & open", all(i["send"]["mode"] == "copy_open" for i in st2["items"]))
check("without --allow-send approve -> 409", req(base2, "/api/approve", {
    "item_id": t2["id"], "final_text": "hello", "confirm": True, "dest": None, "idem_key": "key-000003"}, CONFIRM)[0] == 409)

# ---- hide
check("Done hides the card", req(base2, "/api/hide", {"item_id": t2["id"], "for": "done"})[0] == 200 and
      all(i["id"] != t2["id"] for i in json.loads(req(base2, "/api/state")[1])["items"]))

# ---- token
config.TOKEN = "s3cret-token"
check("with HI_TOKEN the page needs the token", req(base2, "/api/state")[0] == 401)
check("the token in the link opens it", req(base2, "/api/state?t=s3cret-token")[0] == 200)
config.TOKEN = ""
httpd2.shutdown()

# ---- library-level guards
t = engine.find(top["id"])
r = send.approve_and_send(t, "hello there", idem_key="key-000004", allow_send=True, demo=True)
check("approve_and_send defaults to a dry run", r.get("dry_run") is True)
try:
    slack.api("reactions.add", channel="C1", name="x", timestamp="1.0")
    check("slack reader refuses write methods", False)
except slack.SlackError:
    check("slack reader refuses write methods", True)
res = placeholders.scrub({"draft_reply": "the color is [HEX], ok?", "question_for_you": ""})
check("a draft with a blank is dropped", res["draft_reply"] == "" and "hex" in res["question_for_you"].lower())

# ---- the LLM path, with a fake model command
fake = os.path.join(config.HOME, "fake_llm.py")
with open(fake, "w") as f:
    f.write("import sys,json;sys.stdin.read();print(json.dumps({'priority':4,'why':'w','summary':'s','needs_reply':True,"
            "'found':[{'fact':'f','source':'thread'}],'question_for_you':'','draft_reply':'sure, {name}','language':'en'}))")
config.LLM_CMD = "%s %s" % (shlex.quote(sys.executable), shlex.quote(fake))
a = dig.analyze(dict(engine.find(top["id"]), last_ts=1.0), list(engine.rows.values()))
check("LLM answer parsed and placeholder scrubbed", a["status"] == "done" and a["priority"] == 4 and a["draft_reply"] == "")
config.LLM_CMD = ""

# ---- Gmail thread logic, offline (fake IMAP messages)
import email as _email  # noqa: E402
from homework_inbox import gmail  # noqa: E402


def _msg(frm, to, subj, date, body, extra=""):
    return _email.message_from_string("From: %s\nTo: %s\nSubject: %s\nDate: %s\nMessage-ID: <%s@example.com>\n%s\n%s"
                                      % (frm, to, subj, date, abs(hash(body)), extra, body))


class _Conn:
    def uid(self, *a):
        return "OK", [b"1 2 3 4 5"]

    def logout(self):
        pass


config.GMAIL_USER, config.GMAIL_PASSWORD = "me@example.com", "x"
config.SELF_ADDRESSES = {"me@example.com"}
gmail._connect = lambda: _Conn()
gmail._fetch_messages = lambda conn, uids: [
    ("11", _msg("me@example.com", "a@example.com", "plan", "Mon, 1 Jan 2024 10:00:00 +0000", "here is the plan")),
    ("11", _msg("A <a@example.com>", "me@example.com", "Re: plan", "Mon, 1 Jan 2024 11:00:00 +0000",
                "Can you confirm Friday?\n\nOn Mon someone wrote:\n> here is the plan")),
    ("22", _msg("B <b@example.com>", "me@example.com", "hi", "Mon, 1 Jan 2024 09:00:00 +0000", "question?")),
    ("22", _msg("m.e+x@example.com", "b@example.com", "Re: hi", "Mon, 1 Jan 2024 09:30:00 +0000", "answered")),
    ("33", _msg("News <news@example.com>", "me@example.com", "Weekly", "Mon, 1 Jan 2024 12:00:00 +0000", "read this",
                "List-Unsubscribe: <https://example.com/u>")),
]
config.SELF_ADDRESSES.add("m.e+x@example.com")
rows = {r["thread_id"]: r for r in gmail.fetch()}
check("gmail: their last message opens the thread", rows["gmail:11"]["last_dir"] == "in" and rows["gmail:11"]["kind"] == "ask")
check("gmail: quoted history is cut", "here is the plan" not in rows["gmail:11"]["last_text"])
check("gmail: your reply closes the thread", rows["gmail:22"]["last_dir"] == "out")
check("gmail: newsletters never open a thread", "gmail:33" not in rows)

print("\n%d failed" % len(FAILS) if FAILS else "\nall passed")
sys.exit(1 if FAILS else 0)
