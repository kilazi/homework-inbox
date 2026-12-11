"""Web server (standard library only): serves the page and a small JSON API, rescans each channel on its own timer
and digs every open thread in the background.

Nothing here sends on its own. POST /api/approve is the only route that can send, one item per call, and only
when every check passes: same origin, the confirm header, confirm=true, the audience the sheet showed, a fresh
idempotency key, and the server started with --allow-send. A card leaves the page only when a later scan sees your
reply in the channel itself."""
import concurrent.futures as cf
import hmac
import json
import os
import threading
import time
import traceback
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import config, dig, send, store

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "page.html")
CONFIRM_SEND = "yes-i-tapped-send"


class Engine:
    def __init__(self, demo=False, allow_send=False):
        self.demo, self.allow_send = demo, allow_send
        self.lock = threading.Lock()
        self.parts = {}          # channel -> {"rows": [...], "at", "error"}
        self.analyses = {}       # dig key -> result
        self.inflight = set()
        self.pool = cf.ThreadPoolExecutor(max(1, config.DIG_WORKERS))
        self.state = {"items": [], "fyi": [], "health": [], "generated": None}
        if demo:
            from . import demo as d
            self.channels = [("demo", d)]
        else:
            from . import gmail, slack
            self.channels = [("gmail", gmail), ("slack", slack)]

    # ------------------------------------------------------------------ scanning
    def scan_once(self, name, mod):
        t0 = time.time()
        try:
            rows = mod.fetch()
            part = {"rows": rows, "at": time.time(), "dur": round(time.time() - t0, 1), "error": None}
        except Exception as e:
            old = self.parts.get(name) or {"rows": []}
            part = dict(old, at=old.get("at"), error="%s: %s" % (type(e).__name__, str(e)[:200]))
        with self.lock:
            self.parts[name] = part
        self.publish()

    def loop(self, name, mod):
        while True:
            self.scan_once(name, mod)
            time.sleep(max(15, config.SCAN_EVERY))

    def start(self):
        for name, mod in self.channels:
            threading.Thread(target=self.loop, args=(name, mod), daemon=True).start()

    # ------------------------------------------------------------------ homework
    def kick(self, items):
        for t in items:
            k = dig.key_of(t)
            if k in self.analyses or k in self.inflight:
                continue
            self.inflight.add(k)
            self.pool.submit(self._dig, t, k, False)

    def _dig(self, t, k, force):
        try:
            if self.demo and not config.llm_configured():
                from . import demo as d
                r = d.analyze(t)
            else:
                r = dig.analyze(t, list(getattr(self, "rows", {}).values()), force=force)
        except Exception as e:
            traceback.print_exc()
            r = dict(dig.heuristic(t), status="error", error=str(e)[:200])
        with self.lock:
            self.analyses[k] = r
            self.inflight.discard(k)
        self.publish(kick=False)

    def redig(self, item_id):
        t = self.find(item_id)
        if not t:
            return False
        k = dig.key_of(t)
        with self.lock:
            self.analyses.pop(k, None)
            self.inflight.add(k)
        self.pool.submit(self._dig, t, k, True)
        self.publish(kick=False)
        return True

    # ------------------------------------------------------------------ page state
    def publish(self, kick=True):
        with self.lock:
            parts = {k: dict(v) for k, v in self.parts.items()}
        hidden = store.hidden_keys()
        now = time.time()
        open_rows = []
        for name, p in parts.items():
            for r in p.get("rows") or []:
                if r.get("last_dir") == "in" and (r["thread_id"], float(r.get("last_ts") or 0)) not in hidden:
                    open_rows.append(r)
        items, fyi = [], []
        for t in open_rows:
            k = dig.key_of(t)
            a = self.analyses.get(k)
            status = (a or {}).get("status") or ("researching" if k in self.inflight else "queued")
            kind = t.get("kind")
            if a and a.get("status") == "done":
                kind = "ask" if a.get("needs_reply") else "fyi"
            sm = send.send_mode(t, self.allow_send, self.demo) if kind == "ask" else {"mode": "copy_open"}
            since = t.get("first_in_ts") or t.get("last_ts")
            it = {"id": t["thread_id"], "channel": t["channel"], "name": t.get("name") or t.get("who"),
                  "who": t.get("who"), "group": t.get("group") or "", "subject": t.get("subject") or "",
                  "since": since, "last_ts": t.get("last_ts"), "last_text": t.get("last_text") or "",
                  "url": t.get("url") or "", "n_in": t.get("n_in") or 1, "status": status,
                  "prio": int((a or {}).get("priority") or (3 if kind == "ask" else 1)),
                  "why": (a or {}).get("why") or "", "summary": (a or {}).get("summary") or "",
                  "found": (a or {}).get("found") or [], "question": (a or {}).get("question_for_you") or "",
                  "draft": (a or {}).get("draft_reply") or "", "no_draft": (a or {}).get("no_draft_reason") or "",
                  "error": (a or {}).get("error") or "",
                  "send": {x: sm.get(x) for x in ("mode", "via", "why", "dest", "cc")},
                  "late": now - (since or now) > config.LATE_MINUTES * 60}
            (items if kind == "ask" else fyi).append(it)
        items.sort(key=lambda i: (-i["prio"], i["since"] or 0))
        fyi.sort(key=lambda i: -(i["last_ts"] or 0))
        health = []
        for name, mod in self.channels:
            p = parts.get(name)
            h = {"channel": name, "ok": bool(p and not p.get("error")), "at": (p or {}).get("at"),
                 "note": (p or {}).get("error") or ("" if p else "first read running")}
            try:
                hh = mod.health()
                if not hh.get("ok"):
                    h.update(ok=False, note=h["note"] or hh.get("note"))
            except Exception as e:
                h.update(ok=False, note=str(e)[:200])
            health.append(h)
        st = {"items": items, "fyi": fyi, "health": health, "generated": now, "demo": self.demo,
              "allow_send": self.allow_send, "llm": config.llm_configured() or self.demo,
              "late_minutes": config.LATE_MINUTES}
        with self.lock:
            self.state = st
            self.rows = {t["thread_id"]: t for t in open_rows}
        if kick:
            self.kick(open_rows)
        return st

    def find(self, item_id):
        with self.lock:
            return dict(getattr(self, "rows", {}).get(item_id) or {}) or None


# ---------------------------------------------------------------------- HTTP

def make_handler(engine):
    class H(BaseHTTPRequestHandler):
        server_version = "homework-inbox"

        def log_message(self, fmt, *a):
            pass

        def _send(self, code, body, ctype="application/json", extra=None):
            b = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)

        def _authed(self):
            if not config.TOKEN:
                return True, None
            q = parse_qs(urlsplit(self.path).query)
            if q.get("t") and hmac.compare_digest(q["t"][0], config.TOKEN):
                return True, "hi_t=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=31536000" % config.TOKEN
            c = SimpleCookie(self.headers.get("Cookie") or "")
            ok = "hi_t" in c and hmac.compare_digest(c["hi_t"].value, config.TOKEN)
            return ok, None

        def _same_origin(self):
            o = self.headers.get("Origin") or self.headers.get("Referer") or ""
            host = self.headers.get("Host") or ""
            return bool(o and host and urlsplit(o).netloc == host)

        def do_GET(self):
            ok, cookie = self._authed()
            if not ok:
                return self._send(401, {"error": "open the link with ?t=<your HI_TOKEN> once"})
            path = urlsplit(self.path).path
            extra = {"Set-Cookie": cookie} if cookie else None
            if path in ("/", "/index.html"):
                with open(PAGE, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8", extra)
            if path == "/api/state":
                with engine.lock:
                    st = dict(engine.state)
                st["now"] = time.time()
                return self._send(200, st, extra=extra)
            if path == "/healthz":
                return self._send(200, {"ok": True, "generated": engine.state.get("generated")})
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            ok, _ = self._authed()
            if not ok:
                return self._send(401, {"error": "unauthorized"})
            if not self._same_origin():
                return self._send(403, {"error": "same-origin only"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 200000)) or b"{}")
            except ValueError:
                return self._send(400, {"error": "bad json"})
            path = urlsplit(self.path).path
            if path == "/api/approve":
                code, res = approve(engine, self.headers, body)
                return self._send(code, res)
            if path == "/api/hide":
                t = engine.find(body.get("item_id"))
                if not t:
                    return self._send(404, {"error": "not on the page any more; reload"})
                until = {"done": 0, "2h": time.time() + 7200, "tomorrow": _tomorrow_9()}.get(body.get("for"))
                if until is None:
                    return self._send(400, {"error": "for must be done, 2h or tomorrow"})
                store.hide(t["thread_id"], float(t.get("last_ts") or 0), until, body.get("for"))
                engine.publish(kick=False)
                return self._send(200, {"ok": True, "note": "hidden until a new message arrives"
                                        if until == 0 else "hidden for now"})
            if path == "/api/redig":
                return self._send(200 if engine.redig(body.get("item_id")) else 404, {"ok": True})
            return self._send(404, {"error": "not found"})

        def do_OPTIONS(self):
            self._send(405, {"error": "no cross-origin requests"})

    return H


def approve(engine, headers, body):
    """Every check runs before anything is sent. Returns (http_code, json)."""
    if headers.get("X-HI-Confirm") != CONFIRM_SEND:
        return 400, {"error": "missing confirm header"}
    item_id, text = body.get("item_id"), (body.get("final_text") or "").strip()
    if not item_id or not text or body.get("confirm") is not True:
        return 400, {"error": "item_id, final_text and confirm=true required"}
    t = engine.find(item_id)
    if t is None:
        return 404, {"error": "this thread is not open any more (maybe already answered); reload"}
    if not engine.allow_send:
        return 409, {"error": "sending is off; use Copy & open (start with --allow-send to send from the page)"}
    m = send.send_mode(t, engine.allow_send, engine.demo)
    if m.get("mode") != "send":
        return 409, {"error": "this thread cannot be sent from here: %s" % m.get("why")}
    if body.get("dest") != m.get("dest"):
        return 409, {"error": "the audience changed since you confirmed (%s); reload" % m.get("dest")}
    res = send.approve_and_send(t, text, idem_key=str(body.get("idem_key") or ""), allow_send=engine.allow_send,
                                demo=engine.demo, dry_run=False)
    if not res.get("ok"):
        return 502, {"error": "not sent: %s" % res.get("error")}
    return 200, {"ok": True, "note": "Sent. The card stays until your reply shows up in the channel.",
                 "result": res.get("result")}


def _tomorrow_9():
    lt = time.localtime(time.time() + 86400)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 9, 0, 0, 0, 0, -1))


def serve(host="127.0.0.1", port=8765, demo=False, allow_send=False, start=True):
    engine = Engine(demo=demo, allow_send=allow_send)
    if start:
        engine.start()
    httpd = ThreadingHTTPServer((host, port), make_handler(engine))
    return engine, httpd
