"""Local SQLite file: cached analyses, the send audit, send claims (idempotency) and hidden cards."""
import hashlib
import json
import os
import sqlite3
import threading
import time

from . import config

_lock = threading.Lock()
_conn = None


def db():
    global _conn
    if _conn is None:
        os.makedirs(os.path.dirname(config.DB_PATH), exist_ok=True)
        _conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, isolation_level=None)
        _conn.executescript("""
        CREATE TABLE IF NOT EXISTS analysis (key TEXT PRIMARY KEY, at REAL, result TEXT);
        CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY, at REAL, item_id TEXT, channel TEXT,
            recipient TEXT, text TEXT, dry_run INTEGER, ok INTEGER, result TEXT, actor TEXT);
        CREATE TABLE IF NOT EXISTS claims (idem_key TEXT PRIMARY KEY, at REAL, item_id TEXT, text_hash TEXT,
            state TEXT);
        CREATE TABLE IF NOT EXISTS hidden (thread_id TEXT, last_ts REAL, until REAL, reason TEXT,
            PRIMARY KEY (thread_id, last_ts));
        """)
    return _conn


def text_hash(item_id, text):
    return hashlib.sha256(("%s\n%s" % (item_id, text.strip())).encode()).hexdigest()


def get_analysis(key):
    with _lock:
        r = db().execute("SELECT result FROM analysis WHERE key = ?", (key,)).fetchone()
    return json.loads(r[0]) if r else None


def put_analysis(key, result):
    with _lock:
        db().execute("INSERT OR REPLACE INTO analysis VALUES (?, ?, ?)", (key, time.time(), json.dumps(result)))


def log_audit(item_id, channel, recipient, text, dry_run, ok, result, actor):
    with _lock:
        c = db().execute("INSERT INTO audit (at, item_id, channel, recipient, text, dry_run, ok, result, actor) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (time.time(), item_id, channel, recipient, text, int(bool(dry_run)), int(bool(ok)),
                          json.dumps(result, default=str)[:4000], actor))
        return c.lastrowid


def claim(idem_key, item_id, text, window_s=86400):
    """Reserve one send before it happens. Refuses a reused key, and the same text to the same item within
    window_s unless that earlier attempt was answered 'not sent'. Returns (ok, why)."""
    h = text_hash(item_id, text)
    with _lock:
        c = db()
        if c.execute("SELECT 1 FROM claims WHERE idem_key = ?", (idem_key,)).fetchone():
            return False, "this confirm was already used; reload and confirm again"
        r = c.execute("SELECT state FROM claims WHERE text_hash = ? AND at > ? AND state != 'failed'",
                      (h, time.time() - window_s)).fetchone()
        if r:
            return False, ("the same text to the same thread is already %s; check the thread before sending again"
                           % ("sent" if r[0] == "sent" else "in flight or of unknown outcome"))
        c.execute("INSERT INTO claims VALUES (?, ?, ?, ?, 'pending')", (idem_key, time.time(), item_id, h))
    return True, ""


def settle(idem_key, state):
    """state: sent | unknown (both keep blocking a resend) | failed (the sender said it did not send)."""
    with _lock:
        db().execute("UPDATE claims SET state = ? WHERE idem_key = ?", (state, idem_key))


def hide(thread_id, last_ts, until, reason):
    with _lock:
        db().execute("INSERT OR REPLACE INTO hidden VALUES (?, ?, ?, ?)", (thread_id, last_ts, until, reason))


def hidden_keys(now=None):
    """(thread_id, last_ts) pairs hidden right now. A new message changes last_ts, so the card comes back."""
    now = now or time.time()
    with _lock:
        rows = db().execute("SELECT thread_id, last_ts FROM hidden WHERE until = 0 OR until > ?", (now,)).fetchall()
    return {(r[0], float(r[1] or 0)) for r in rows}
