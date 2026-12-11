"""Gmail adapter. Reads over IMAP in read-only mode (EXAMINE + BODY.PEEK: nothing is marked read, moved or
labelled). Sending lives in send_reply() below and is called only from send.approve_and_send().

A thread is open when its last real message is from someone else. Your own addresses (HI_GMAIL_USER plus
HI_SELF_ADDRESSES) count as "out". Automated mail (mailing lists, no-reply senders, auto-replies, bulk headers)
never opens a thread and never closes one."""
import email
import email.header
import email.utils
import html as htmllib
import imaplib
import re
import smtplib
import socket
import time
from email.mime.text import MIMEText

from . import config

AUTO_LOCAL = re.compile(
    r"^(no[-_.]?reply|do[-_.]?not[-_.]?reply|notifications?|notify|alerts?|mailer[-_.]?daemon|postmaster|bounces?|"
    r"news(letter)?s?|digest|updates?|marketing|billing|receipts?|invoices?|orders?|security|verify|automated|"
    r"system|calendar.*|invitations?|feedback|survey|info|hello|team|support)$", re.I)
AUTO_SUBJECT = re.compile(
    r"(receipt|invoice|your order|newsletter|webinar|verification code|verify your|password reset|security alert|"
    r"sign[- ]in|login code|invitation:|accepted:|declined:|out of office|automatic reply|auto[- ]?reply|"
    r"delivery status notification|undeliverable|shared with you|invited you|commented on|mentioned you)", re.I)
ASK = re.compile(
    r"(\?|\b(can|could|would|will) you\b|\bplease\b|\blet me know\b|\blmk\b|\bneed (you|your)\b|\bany (update|news)\b|"
    r"\bwaiting (on|for)\b|\bfollow(ing)? up\b|\bconfirm\b|\breview\b|\bthoughts\b|\bpor favor\b|\bnecesito\b|"
    r"\bpodr[ií]as\b|\bavisame\b)", re.I)
QUERY = "newer_than:%dd -in:spam -in:trash -in:chats -category:promotions -category:social -category:forums"

_seen = {"ts": None}


class Unknown(RuntimeError):
    """The message may have gone out. Never retried automatically."""


def configured():
    return bool(config.GMAIL_USER and config.GMAIL_PASSWORD)


def _dec(s):
    out = []
    for part, cs in email.header.decode_header(s or ""):
        out.append(part.decode(cs or "utf-8", "replace") if isinstance(part, bytes) else part)
    return " ".join("".join(out).split())


def _norm(a):
    """Gmail ignores dots and +tags in the local part of gmail.com addresses."""
    a = (a or "").lower()
    local, _, dom = a.partition("@")
    if dom in ("gmail.com", "googlemail.com"):
        local, dom = local.split("+")[0].replace(".", ""), "gmail.com"
    return local + "@" + dom


def _is_self(addr):
    return _norm(addr) in {_norm(x) for x in config.SELF_ADDRESSES}


def _text(msg, limit=6000):
    """Plain text of a message without the quoted history."""
    body = ""
    parts = msg.walk() if msg.is_multipart() else [msg]
    html_body = ""
    for p in parts:
        ct = p.get_content_type()
        if p.get_content_disposition() == "attachment":
            continue
        try:
            raw = p.get_payload(decode=True) or b""
            txt = raw.decode(p.get_content_charset() or "utf-8", "replace")
        except Exception:
            continue
        if ct == "text/plain" and not body:
            body = txt
        elif ct == "text/html" and not html_body:
            html_body = txt
    if not body and html_body:
        body = re.sub(r"(?is)<(script|style).*?</\1>", " ", html_body)
        body = htmllib.unescape(re.sub(r"(?s)<br\s*/?>|</p>", "\n", body))
        body = re.sub(r"<[^>]+>", " ", body)
    lines = []
    for line in body.splitlines():
        if line.startswith(">") or re.match(r"^\s*On .{5,200} wrote:\s*$", line) or re.match(r"^\s*El .{5,200} escribi", line):
            break
        lines.append(line)
    return re.sub(r"[ \t]+", " ", "\n".join(lines)).strip()[:limit]


def automated(msg, addr, subject):
    local = addr.split("@")[0]
    if not addr or AUTO_LOCAL.match(local) or "noreply" in local or "no-reply" in local:
        return True
    if msg.get("List-Unsubscribe") or msg.get("List-Id"):
        return True
    if (msg.get("Precedence") or "").lower() in ("bulk", "list", "junk"):
        return True
    if (msg.get("Auto-Submitted") or "no").lower() != "no":
        return True
    return bool(AUTO_SUBJECT.search(subject or ""))


def _all_mail(conn):
    """The folder flagged \\All (its name depends on the account language)."""
    typ, rows = conn.list()
    for r in rows or []:
        s = r.decode("utf-8", "replace") if isinstance(r, bytes) else str(r)
        if "\\All" in s:
            m = re.search(r'"([^"]+)"\s*$', s) or re.search(r"(\S+)\s*$", s)
            if m:
                return '"%s"' % m.group(1).strip('"')
    return '"[Gmail]/All Mail"'


def _connect():
    conn = imaplib.IMAP4_SSL(config.GMAIL_IMAP_HOST, timeout=30)
    conn.login(config.GMAIL_USER, config.GMAIL_PASSWORD)
    typ, _ = conn.select(_all_mail(conn), readonly=True)
    if typ != "OK":
        raise RuntimeError("could not open All Mail read-only")
    return conn


def _fetch_messages(conn, uids):
    out = []
    for i in range(0, len(uids), 40):
        chunk = b",".join(uids[i:i + 40]).decode()
        typ, data = conn.uid("FETCH", chunk, "(X-GM-THRID BODY.PEEK[]<0.40000>)")
        if typ != "OK":
            raise RuntimeError("IMAP fetch failed")
        for part in data:
            if not isinstance(part, tuple):
                continue
            m = re.search(rb"X-GM-THRID (\d+)", part[0])
            if m:
                out.append((m.group(1).decode(), email.message_from_bytes(part[1])))
    return out


def _ts(msg):
    try:
        return email.utils.parsedate_to_datetime(msg.get("Date")).timestamp()
    except Exception:
        return 0.0


def fetch():
    """All threads of the last HI_GMAIL_DAYS days, open and closed. Raises when Gmail cannot be read."""
    if not configured():
        raise RuntimeError("not set up: run `homework-inbox init` (Gmail address + app password)")
    conn = _connect()
    try:
        typ, data = conn.uid("SEARCH", "X-GM-RAW", '"%s"' % (QUERY % config.GMAIL_DAYS))
        if typ != "OK":
            raise RuntimeError("IMAP search failed")
        uids = (data[0] or b"").split()[-config.GMAIL_MAX:]
        msgs = _fetch_messages(conn, uids)
    finally:
        try:
            conn.logout()
        except Exception:
            pass
    threads = {}
    for thrid, msg in msgs:
        threads.setdefault(thrid, []).append(msg)
    rows = []
    newest = 0.0
    for thrid, ms in threads.items():
        ms.sort(key=_ts)
        hist = []
        for m in ms:
            name, addr = email.utils.parseaddr(_dec(m.get("From")))
            addr = addr.lower()
            subject = _dec(m.get("Subject"))
            newest = max(newest, _ts(m))
            if _is_self(addr):
                d = "out"
            elif automated(m, addr, subject):
                continue
            else:
                d = "in"
            hist.append({"dir": d, "ts": _ts(m), "sender": name or addr, "addr": addr, "text": _text(m),
                         "subject": subject, "msg": m})
        if not hist:
            continue
        last = hist[-1]
        if last["dir"] != "in":
            rows.append({"channel": "gmail", "thread_id": "gmail:" + thrid, "last_dir": "out", "last_ts": last["ts"]})
            continue
        n_in, first_in = 0, last["ts"]
        for h in reversed(hist):
            if h["dir"] != "in":
                break
            n_in, first_in = n_in + 1, h["ts"]
        m = last["msg"]
        others = [a.lower() for _, a in email.utils.getaddresses([_dec(m.get("To")), _dec(m.get("Cc"))]) if a]
        cc = [a for a in dict.fromkeys(others) if a != last["addr"] and not _is_self(a)][:12]
        refs = " ".join(x for x in [(m.get("References") or "").strip(), (m.get("Message-ID") or "").strip()] if x)
        rows.append({
            "channel": "gmail", "thread_id": "gmail:" + thrid, "who": last["addr"], "name": last["sender"],
            "last_dir": "in", "last_text": " ".join(last["text"].split())[:300], "last_ts": last["ts"],
            "first_in_ts": first_in, "n_in": n_in, "subject": last["subject"],
            "kind": "ask" if ASK.search(last["text"] + " " + last["subject"]) else "fyi",
            "url": "https://mail.google.com/mail/u/0/#all/%x" % int(thrid),
            "cc": cc, "message_id": (m.get("Message-ID") or "").strip(), "references": refs,
            "history": [{k: h[k] for k in ("dir", "ts", "sender", "text")} for h in hist[-15:]],
        })
    _seen["ts"] = newest or None
    return rows


def health():
    if not configured():
        return {"ok": False, "last_seen_ts": None, "note": "not set up"}
    return {"ok": True, "last_seen_ts": _seen["ts"], "note": ""}


def search(addr, n=5):
    """Recent subjects + snippets from one address, for the homework. Read-only."""
    if not configured() or not addr:
        return []
    conn = _connect()
    try:
        typ, data = conn.uid("SEARCH", "X-GM-RAW", '"from:%s OR to:%s newer_than:90d"' % (addr, addr))
        uids = (data[0] or b"").split()[-n:] if typ == "OK" else []
        msgs = _fetch_messages(conn, uids) if uids else []
    finally:
        try:
            conn.logout()
        except Exception:
            pass
    return [{"ts": _ts(m), "subject": _dec(m.get("Subject")), "text": _text(m, 600)} for _, m in msgs]


def send_reply(thread, text, cc):
    """Reply in the thread (In-Reply-To + References), to the sender plus the cc list the confirm sheet showed."""
    subject = thread.get("subject") or ""
    if not subject.lower().startswith("re:"):
        subject = "Re: " + subject
    msg = MIMEText(text, "plain", "utf-8")
    msg["From"] = config.GMAIL_USER
    msg["To"] = thread["who"]
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Subject"] = subject
    if thread.get("message_id"):
        msg["In-Reply-To"] = thread["message_id"]
        msg["References"] = thread.get("references") or thread["message_id"]
    mid = email.utils.make_msgid()
    msg["Message-ID"] = mid
    try:
        s = smtplib.SMTP_SSL(config.GMAIL_SMTP_HOST, 465, timeout=30)
        s.login(config.GMAIL_USER, config.GMAIL_PASSWORD)
    except (OSError, smtplib.SMTPException) as e:
        raise RuntimeError("gmail not reached, nothing sent: %s" % e)
    try:
        s.sendmail(config.GMAIL_USER, [thread["who"]] + list(cc), msg.as_string())
    except smtplib.SMTPResponseException as e:
        raise RuntimeError("gmail refused it, nothing sent: %s %s" % (e.smtp_code, e.smtp_error))
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused) as e:
        raise RuntimeError("gmail refused it, nothing sent: %s" % e)
    except (OSError, socket.timeout, smtplib.SMTPException) as e:
        raise Unknown("outcome unknown (%s): check Sent before trying again" % type(e).__name__)
    finally:
        try:
            s.quit()
        except Exception:
            pass
    return {"message_id": mid, "at": time.time()}
