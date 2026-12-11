"""Settings. Every value comes from the environment or from the config file written by `homework-inbox init`
(~/.homework-inbox/config.env by default). Nothing here is required for the demo."""
import os

HOME = os.path.expanduser(os.environ.get("HI_HOME", "~/.homework-inbox"))
CONFIG_FILE = os.path.join(HOME, "config.env")


def _load_file():
    """KEY=value lines from the config file; the real environment wins over the file."""
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass


_load_file()


def env(name, default=""):
    return os.environ.get(name, default).strip()


def env_int(name, default):
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


def env_list(name, default=""):
    return [x.strip().lower() for x in env(name, default).split(",") if x.strip()]


DB_PATH = os.path.join(HOME, "inbox.sqlite")

# Gmail (IMAP to read, SMTP to send; an app password from your Google account)
GMAIL_USER = env("HI_GMAIL_USER")
GMAIL_PASSWORD = env("HI_GMAIL_APP_PASSWORD")
GMAIL_DAYS = env_int("HI_GMAIL_DAYS", 7)
GMAIL_MAX = env_int("HI_GMAIL_MAX", 300)
GMAIL_IMAP_HOST = env("HI_GMAIL_IMAP_HOST", "imap.gmail.com")
GMAIL_SMTP_HOST = env("HI_GMAIL_SMTP_HOST", "smtp.gmail.com")
SELF_ADDRESSES = set(env_list("HI_SELF_ADDRESSES")) | ({GMAIL_USER.lower()} if GMAIL_USER else set())

# Slack (a user token, xoxp-..., from your own Slack app)
SLACK_TOKEN = env("HI_SLACK_TOKEN")
SLACK_DAYS = env_int("HI_SLACK_DAYS", 7)

# LLM: the Anthropic API, or any command that reads a prompt on stdin and prints the answer
ANTHROPIC_KEY = env("ANTHROPIC_API_KEY")
MODEL = env("HI_MODEL", "claude-sonnet-5-5")
LLM_CMD = env("HI_LLM_CMD")
DIG_TIMEOUT = env_int("HI_DIG_TIMEOUT", 120)
DIG_WORKERS = env_int("HI_DIG_WORKERS", 3)

# Who you are, so drafts sound like you and the ranking knows who matters
YOUR_NAME = env("HI_YOUR_NAME", "me")
ABOUT_YOU = env("HI_ABOUT", "")
VIP = env_list("HI_VIP")            # addresses or names that always rank high

SCAN_EVERY = env_int("HI_SCAN_EVERY", 120)
LATE_MINUTES = env_int("HI_LATE_MINUTES", 30)
TOKEN = env("HI_TOKEN")             # if set, the page and API need ?t=<token> once (stored in a cookie)


def llm_configured():
    return bool(ANTHROPIC_KEY or LLM_CMD)
