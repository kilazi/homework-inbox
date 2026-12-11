"""One function, ask(prompt) -> text. Uses HI_LLM_CMD (any command that reads the prompt on stdin and prints the
answer, for example a local model or an agent CLI) or else the Anthropic Messages API with ANTHROPIC_API_KEY.
The model gets text only: no tools, so a message in your inbox cannot make it act."""
import json
import re
import shlex
import subprocess
import urllib.error
import urllib.request

from . import config


class LLMError(RuntimeError):
    pass


def ask(prompt, system="", max_tokens=2000, timeout=None):
    timeout = timeout or config.DIG_TIMEOUT
    if config.LLM_CMD:
        full = (system + "\n\n" + prompt) if system else prompt
        try:
            p = subprocess.run(shlex.split(config.LLM_CMD), input=full, capture_output=True, text=True,
                               timeout=timeout)
        except subprocess.TimeoutExpired:
            raise LLMError("HI_LLM_CMD timed out after %ss" % timeout)
        if p.returncode != 0:
            raise LLMError("HI_LLM_CMD exited %s: %s" % (p.returncode, p.stderr.strip()[:200]))
        return p.stdout
    if not config.ANTHROPIC_KEY:
        raise LLMError("no LLM configured (set ANTHROPIC_API_KEY or HI_LLM_CMD)")
    body = {"model": config.MODEL, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}
    if system:
        body["system"] = system
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
                                 headers={"x-api-key": config.ANTHROPIC_KEY, "anthropic-version": "2023-06-01",
                                          "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise LLMError("Anthropic API HTTP %s: %s" % (e.code, e.read().decode(errors="replace")[:200]))
    except OSError as e:
        raise LLMError("Anthropic API unreachable: %s" % e)
    return "".join(b.get("text", "") for b in d.get("content") or [] if b.get("type") == "text")


def parse_json(text):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except ValueError:
            return None
    return None
