"""Command line: `homework-inbox` serves the page; `init` stores your settings; `scan` prints the queue once."""
import argparse
import getpass
import json
import os
import sys
import time

from . import __version__, config


def init():
    """Ask for the few settings in plain words and store them in the config file (mode 600)."""
    print("homework-inbox setup. Press Enter to skip anything; you can rerun this any time.\n")
    vals = {}
    q = [("HI_YOUR_NAME", "Your first name (drafts are written as you)", False),
         ("HI_GMAIL_USER", "Gmail address", False),
         ("HI_GMAIL_APP_PASSWORD", "Gmail app password (Google account > Security > App passwords)", True),
         ("HI_SLACK_TOKEN", "Slack user token, xoxp-... (see README for scopes)", True),
         ("ANTHROPIC_API_KEY", "Anthropic API key for homework + drafts (or leave empty and set HI_LLM_CMD)", True),
         ("HI_VIP", "VIP addresses or names, comma separated", False)]
    for k, label, secret in q:
        cur = os.environ.get(k, "")
        shown = ("set" if cur else "empty") if secret else (cur or "empty")
        v = (getpass.getpass if secret else input)("%s [%s]: " % (label, shown)).strip()
        if v or cur:
            vals[k] = v or cur
    os.makedirs(config.HOME, exist_ok=True)
    fd = os.open(config.CONFIG_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        for k, v in vals.items():
            f.write("%s=%s\n" % (k, v))
    os.chmod(config.CONFIG_FILE, 0o600)
    print("\nSaved to %s. Now run: homework-inbox" % config.CONFIG_FILE)


def scan(demo):
    """Read every channel once, do the homework, print the queue as JSON."""
    from .server import Engine
    e = Engine(demo=demo)
    for name, mod in e.channels:
        e.scan_once(name, mod)
    deadline = time.time() + config.DIG_TIMEOUT + 10
    while time.time() < deadline:
        with e.lock:
            busy = bool(e.inflight)
        if not busy:
            break
        time.sleep(0.2)
    st = e.publish(kick=False)
    json.dump({k: st[k] for k in ("items", "fyi", "health")}, sys.stdout, indent=1, default=str, ensure_ascii=False)
    print()


def main(argv=None):
    p = argparse.ArgumentParser(prog="homework-inbox", description="Your Gmail + Slack, ranked, researched and "
                                "drafted on one page. Nothing is sent without a tap to confirm per message.")
    p.add_argument("command", nargs="?", default="serve", choices=["serve", "init", "scan"])
    p.add_argument("--demo", action="store_true", help="made-up inbox, nothing leaves your machine")
    p.add_argument("--host", default=os.environ.get("HI_HOST", "127.0.0.1"),
                   help="bind address (default 127.0.0.1; use 0.0.0.0 only with HI_TOKEN set)")
    p.add_argument("--port", type=int, default=int(os.environ.get("HI_PORT", "8765")))
    p.add_argument("--allow-send", action="store_true", help="let the page send after your per-item confirm")
    p.add_argument("--version", action="version", version=__version__)
    a = p.parse_args(argv)
    if a.command == "init":
        return init()
    if a.command == "scan":
        return scan(a.demo)
    if a.host not in ("127.0.0.1", "localhost", "::1") and not config.TOKEN:
        sys.exit("refusing to listen on %s without HI_TOKEN set (anyone on the network could read your inbox)" % a.host)
    if not a.demo and not (config.GMAIL_USER or config.SLACK_TOKEN):
        print("No Gmail or Slack set up yet: run `homework-inbox init`, or try `homework-inbox --demo`.")
    from .server import serve
    engine, httpd = serve(a.host, a.port, demo=a.demo, allow_send=a.allow_send)
    url = "http://%s:%d/" % ("127.0.0.1" if a.host in ("0.0.0.0", "::") else a.host, a.port)
    print("homework-inbox %s on %s%s%s" % (__version__, url, "  (demo)" if a.demo else "",
                                            "  sending ON (per-item confirm)" if a.allow_send else "  sending off"), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
