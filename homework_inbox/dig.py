"""The homework for one open thread: gather what is known (the thread, the same person elsewhere on the page, past
mail with them), then one LLM call that ranks it, says why, lists facts found with their source, asks the one
question only you can answer, and drafts a reply. It never sends anything."""
import time

from . import config, llm, placeholders, store

PROMPT_VERSION = "p1"

RULES = """Priority 1-5 (5 = drop everything):
5: a VIP with something urgent; a client or customer blocked or upset; money, legal or a hard deadline today; a promise
   the user made that is now overdue.
4: paying work or a ready-to-buy lead asking something; anything the user has owed an answer for more than 24 h.
3: a real person with a real question for the user, no time pressure.
2: light coordination, a group where the user is loosely involved.
1: thanks, FYI, reactions, notes, automated messages.
Waiting time raises priority. Judge by meaning, not keywords."""

VOICE = """Draft rules (the draft is only a proposal; the user edits or approves it before anything is sent):
- Same language as the thread. Short, plain, no emojis, no sign-off, no subject line.
- Open with the substance: the answer, the status, the fact. Use only facts from the thread and the evidence.
- Never invent facts, prices, dates, links or names.
- Never commit the user to money, a date, a time or an action ("I'll send it tomorrow", "I'll check") unless the
  thread shows they already said it. Put that decision in question_for_you instead.
- Never write a blank to fill in ([name], {date}, <link>, TBD, XXX). If a fact is missing, leave it out and ask it
  in question_for_you.
- Never mention AI, a model, or that something was looked up.
- If no reply is needed, or nothing useful can be said before the user decides, draft_reply = ""."""

SHAPE = """Answer with one JSON object and nothing else:
{"priority": 1-5, "why": "one line: why it ranks here", "summary": "1-2 lines: what they want",
 "needs_reply": true/false, "found": [{"fact": "...", "source": "where you saw it"}],
 "question_for_you": "the one thing only the user can decide, or empty",
 "draft_reply": "the reply, or empty", "language": "en|es|..."}"""


def key_of(t):
    return "%s|%s|%s" % (t["thread_id"], t.get("last_ts"), PROMPT_VERSION)


def _ago(ts):
    m = int(max(0, time.time() - (ts or 0)) // 60)
    return "%d min" % m if m < 120 else ("%d h" % (m // 60) if m < 2880 else "%d days" % (m // 1440))


def evidence(t, page_items):
    """Text the model sees, capped at ~14k characters."""
    out = ["THREAD on %s with %s%s, last message %s ago%s:" % (
        t["channel"], t.get("name") or t.get("who"), (" (%s)" % t["group"]) if t.get("group") else "",
        _ago(t.get("last_ts")), (", subject: " + t["subject"]) if t.get("subject") else "")]
    for h in (t.get("history") or [])[-15:]:
        who = config.YOUR_NAME + " (the user)" if h["dir"] == "out" else h.get("sender") or "them"
        out.append("[%s ago] %s: %s" % (_ago(h.get("ts")), who, (h.get("text") or "")[:1500]))
    name = (t.get("name") or "").lower()
    same = [i for i in page_items if i["thread_id"] != t["thread_id"] and name and
            ((i.get("name") or "").lower() == name or (i.get("who") or "") == t.get("who"))]
    for i in same[:3]:
        out.append("SAME PERSON ON %s (open thread, %s ago): %s" % (i["channel"], _ago(i.get("last_ts")),
                                                                 i.get("last_text", "")))
    if t["channel"] == "gmail":
        try:
            from . import gmail
            for m in gmail.search(t.get("who"), 5):
                out.append("PAST MAIL (%s ago) %s: %s" % (_ago(m["ts"]), m["subject"], m["text"][:400]))
        except Exception as e:
            out.append("(past mail not read: %s)" % type(e).__name__)
    return "\n".join(out)[:14000]


def heuristic(t):
    """Ranking without an LLM: VIPs, questions and waiting time. No draft."""
    age_h = (time.time() - (t.get("first_in_ts") or t.get("last_ts") or time.time())) / 3600
    p = 3 if t.get("kind") == "ask" else 1
    if age_h > 24 and p > 1:
        p += 1
    if (t.get("who") or "").lower() in config.VIP or (t.get("name") or "").lower() in config.VIP:
        p = max(p, 4)
    return {"status": "off", "priority": min(p, 5), "why": "asked %s ago" % _ago(t.get("first_in_ts") or t.get("last_ts"))
            if t.get("kind") == "ask" else "no question found", "summary": t.get("last_text", "")[:200],
            "needs_reply": t.get("kind") == "ask", "found": [], "question_for_you": "", "draft_reply": "",
            "no_draft_reason": "no LLM set up (ANTHROPIC_API_KEY or HI_LLM_CMD)"}


def analyze(t, page_items=(), force=False):
    k = key_of(t)
    if not force:
        hit = store.get_analysis(k)
        if hit:
            return hit
    if not config.llm_configured():
        return heuristic(t)
    vip = ", ".join(config.VIP) or "none set"
    system = ("You do the homework on one message waiting for %s before they open it.%s VIPs: %s.\n\n%s\n\n%s\n\n%s"
              % (config.YOUR_NAME, (" About them: " + config.ABOUT_YOU) if config.ABOUT_YOU else "", vip,
                 RULES, VOICE, SHAPE))
    t0 = time.time()
    try:
        raw = llm.ask(evidence(t, page_items), system=system)
    except llm.LLMError as e:
        return dict(heuristic(t), status="error", error=str(e)[:300])
    res = llm.parse_json(raw)
    if not isinstance(res, dict) or "priority" not in res:
        return dict(heuristic(t), status="error", error="the model did not answer in JSON")
    try:
        res["priority"] = max(1, min(5, int(res.get("priority") or 3)))
    except (TypeError, ValueError):
        res["priority"] = 3
    res["found"] = [f for f in (res.get("found") or []) if isinstance(f, dict) and f.get("fact") and f.get("source")]
    for f in ("why", "summary", "question_for_you", "draft_reply"):
        res[f] = str(res.get(f) or "").strip()
    placeholders.scrub(res)
    res["status"], res["ms"] = "done", int((time.time() - t0) * 1000)
    store.put_analysis(k, res)
    return res
