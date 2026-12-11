"""Made-up inbox for `homework-inbox --demo`: invented people at example.com, canned homework, and a sender that
only writes to the local audit log. Nothing leaves your machine in demo mode."""
import time

_T0 = time.time()


def _ago(minutes):
    return _T0 - minutes * 60


THREADS = [
    {"channel": "gmail", "thread_id": "gmail:demo1", "who": "dana@example.com", "name": "Dana (client)",
     "subject": "Invoice 0142 and the launch date", "kind": "ask", "first_in_ts": _ago(190), "n_in": 2,
     "history": [
         {"dir": "out", "ts": _ago(1500), "sender": "you", "text": "Staging is up with the new checkout. Invoice 0142 attached."},
         {"dir": "in", "ts": _ago(190), "sender": "Dana", "text": "Thanks! Checkout looks good on staging."},
         {"dir": "in", "ts": _ago(185), "sender": "Dana", "text": "Can we still launch on Thursday? Finance also asks if 0142 is net 15 or net 30."}],
     "cc": ["finance@example.com"], "url": "https://mail.google.com/"},
    {"channel": "slack", "thread_id": "slack:D0DEMO1:dm", "who": "U0DEMO1", "name": "Sam (teammate)",
     "kind": "ask", "first_in_ts": _ago(42), "n_in": 1, "url": "https://slack.com/",
     "history": [
         {"dir": "out", "ts": _ago(300), "sender": "you", "text": "pushed the fix for the login redirect"},
         {"dir": "in", "ts": _ago(42), "sender": "Sam", "text": "is the redirect fix on main or still on your branch? want to cut the release"}]},
    {"channel": "slack", "thread_id": "slack:C0DEMO2:1700000000.000100", "who": "U0DEMO2", "name": "Lee",
     "group": "#design", "kind": "ask", "first_in_ts": _ago(1600), "n_in": 1, "url": "https://slack.com/",
     "history": [
         {"dir": "in", "ts": _ago(1600), "sender": "Lee", "text": "@you which of the two header options should we ship, A or B?"}]},
    {"channel": "gmail", "thread_id": "gmail:demo2", "who": "ana@example.org", "name": "Ana",
     "subject": "Re: coffee", "kind": "fyi", "first_in_ts": _ago(600), "n_in": 1, "url": "https://mail.google.com/",
     "history": [
         {"dir": "out", "ts": _ago(900), "sender": "you", "text": "great to meet you today"},
         {"dir": "in", "ts": _ago(600), "sender": "Ana", "text": "Likewise, thanks for the coffee!"}]},
]

HOMEWORK = {
    "gmail:demo1": {"priority": 5, "why": "Paying client; launch date and invoice terms both wait on you",
                    "summary": "Dana wants to know if Thursday's launch still holds and whether invoice 0142 is net 15 or net 30.",
                    "needs_reply": True,
                    "found": [{"fact": "Staging has the new checkout and Dana confirmed it works", "source": "this thread, 3 h ago"},
                              {"fact": "Invoice 0142 went out yesterday with the staging note", "source": "your mail, yesterday"}],
                    "question_for_you": "Net 15 or net 30 on invoice 0142?",
                    "draft_reply": "Hi Dana, glad checkout looks right. Thursday still works from our side: staging is the build we ship."},
    "slack:D0DEMO1:dm": {"priority": 4, "why": "Blocks Sam's release cut",
                         "summary": "Sam asks if the login redirect fix is merged to main.", "needs_reply": True,
                         "found": [{"fact": "You told Sam you pushed the redirect fix", "source": "this DM, 5 h ago"}],
                         "question_for_you": "Is it merged to main yet?",
                         "draft_reply": "it's pushed to my branch; if main doesn't have it yet, cut the release from my branch"},
    "slack:C0DEMO2:1700000000.000100": {"priority": 3, "why": "Direct question in #design, waiting a day",
                                        "summary": "Lee needs a pick between header option A and B.", "needs_reply": True,
                                        "found": [], "question_for_you": "A or B?", "draft_reply": ""},
    "gmail:demo2": {"priority": 1, "why": "A thank-you; nothing asked", "summary": "Ana says thanks for the coffee.",
                    "needs_reply": False, "found": [], "question_for_you": "", "draft_reply": ""},
}


def fetch():
    out = []
    for t in THREADS:
        t = dict(t)
        last = t["history"][-1]
        t.update(last_dir=last["dir"], last_ts=last["ts"], last_text=last["text"][:300])
        out.append(t)
    return out


def health():
    return {"ok": True, "last_seen_ts": max(h["ts"] for t in THREADS for h in t["history"]), "note": "demo data"}


def analyze(t):
    r = dict(HOMEWORK.get(t["thread_id"]) or {})
    r["status"] = "done" if r else "off"
    return r
