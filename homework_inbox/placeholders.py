"""A draft must never carry a blank to fill in ([name], {date}, <link>, TBD, XXX, ___). A draft that has one is
dropped and the missing fact becomes the question for you, so one tap can never send a bracket."""
import re

PLACEHOLDER = re.compile(
    r"\[[^\[\]\n]{1,60}\]"
    r"|\{\{?[^{}\n]{0,60}\}?\}"
    r"|<(?![a-z][\w.+-]*@)(?!https?:)[A-Za-z][^<>\n@/]{0,38}>"
    r"|\bTB[DAC]\b"
    r"|\bX{3,}\b|\bx{3,}\b"
    r"|_{3,}"
    r"|\b(?:insert|add|put)\s+[\w\s]{1,30}\s+here\b",
    re.I)


def find(text):
    return [m.group(0) for m in PLACEHOLDER.finditer(text or "")]


def has(text):
    return bool(PLACEHOLDER.search(text or ""))


def scrub(res):
    """In place on an analysis: a draft with a blank is removed and the blank becomes the question for you."""
    d = res.get("draft_reply") or ""
    if has(d):
        ph = find(d)[0]
        inner = re.sub(r"^[\[{<_ ]+|[\]}>_ ]+$", "", ph).strip()
        if not inner or re.fullmatch(r"(?i)tb[dac]|x{3,}|_+", inner):
            inner = "the missing detail"
        res["draft_reply"] = ""
        if not (res.get("question_for_you") or "").strip():
            res["question_for_you"] = "Which %s? The draft needs it." % inner.lower()
        res["no_draft_reason"] = "missing fact first"
    return res
