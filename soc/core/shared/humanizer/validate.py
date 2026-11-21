"""Pre-send gate: validate text against bot-tell thresholds (research §3.2/§6.3).

Human comment mean length ~89.96 chars vs bot 408.75 (ICWSM 2019).
Discourse markers and AI vocabulary are hard content tells.
Every issue: {"code", "severity": "error"|"warn", "detail"}.
"""

import math
import re

DISCOURSE_MARKERS = [
    "furthermore", "additionally", "moreover", "in conclusion", "in summary",
    "to summarize", "notably", "it is worth noting", "consequently",
    "nevertheless", "nonetheless", "with that said", "to conclude",
    "firstly", "secondly", "lastly",
    "此外", "總而言之", "綜上所述", "值得注意的是", "总的上来说", "總的來說",
    "由此可見", "與此同時", "首先，", "其次，", "最後，", "总而言之", "综上所述",
]

AI_VOCAB = [
    "delve", "tapestry", "leverage", "robust", "nuance", "landscape",
    "embark", "seamless", "testament to", "in today's world", "resonate",
    "elevate", "crucial", "unleash", "embrace", "realm", "game changer",
    "game-changer", "cutting-edge", "revolutionize", "harness", "dive into",
    "ever-evolving", "meticulous", "showcase", "赋能",
]

_SENT_SPLIT = re.compile(r"(?<=[。．！!？?\n])\s*|(?<=[.!?])\s+")
_HASHTAG = re.compile(r"#[\w\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)


def _sentences(text):
    return [s for s in (_SENT_SPLIT.split(text) or []) if s and s.strip()]


def _marker_hits(text):
    low = text.lower()
    hits = []
    for m in DISCOURSE_MARKERS:
        if re.match(r"[a-z]", m[0]):
            if re.search(r"\b" + re.escape(m) + r"\b", low):
                hits.append(m)
        elif m in text or m in low:
            hits.append(m)
    return hits


def _vocab_hits(text):
    low = text.lower()
    hits = []
    for w in AI_VOCAB:
        if re.match(r"[a-z]", w[0]):
            if re.search(r"\b" + re.escape(w) + r"\b", low):
                hits.append(w)
        elif w in text:
            hits.append(w)
    return hits


def validate(text, *, max_chars=200, max_hashtags=3, max_links=1,
             min_burst_stdev=3.0):
    """Return list of issues. severity=="error" should block sending (gate)."""
    issues = []

    if len(text) > max_chars:
        issues.append({"code": "length", "severity": "error",
                       "detail": f"{len(text)} chars > max {max_chars} "
                                 f"(human comment mean is ~90)"})

    markers = _marker_hits(text)
    for m in markers:
        issues.append({"code": "discourse-marker", "severity": "error",
                       "detail": f"'{m}' is a classic AI discourse marker"})

    vocab = _vocab_hits(text)
    for w in vocab:
        issues.append({"code": "ai-vocab", "severity": "warn",
                       "detail": f"'{w}' is an AI-tell word"})
    if len(set(vocab)) >= 3:
        issues.append({"code": "ai-vocab", "severity": "error",
                       "detail": f"{len(set(vocab))} distinct AI-tell words"})

    tags = _HASHTAG.findall(text)
    if len(tags) > max_hashtags:
        issues.append({"code": "hashtag-wall", "severity": "error",
                       "detail": f"{len(tags)} hashtags > {max_hashtags} "
                                 f"(2025 spam crackdown)"})
    elif tags and sum(len(t) for t in tags) > 0.4 * max(len(text), 1):
        issues.append({"code": "hashtag-wall", "severity": "error",
                       "detail": "hashtags dominate the text"})

    links = _URL.findall(text)
    if len(links) > max_links:
        issues.append({"code": "links", "severity": "error",
                       "detail": f"{len(links)} links; humans avg 0.018/comment"})
    elif links:
        issues.append({"code": "links", "severity": "warn",
                       "detail": "1 link present (previews + l.facebook.com wrap)"})

    if "**" in text or "```" in text:
        issues.append({"code": "markdown", "severity": "error",
                       "detail": "markdown residue survives clean()"})

    sents = _sentences(text)
    if len(sents) >= 3:
        lens = [len(s.strip()) for s in sents]
        mean = sum(lens) / len(lens)
        stdev = math.sqrt(sum((x - mean) ** 2 for x in lens) / len(lens))
        if stdev < min_burst_stdev:
            issues.append({"code": "burstiness", "severity": "warn",
                           "detail": f"sentence-length stdev {stdev:.1f} < "
                                     f"{min_burst_stdev}; uniform rhythm = bot"})
    return issues


def gate(issues):
    """Issues that must block a send unless --force."""
    return [i for i in issues if i["severity"] == "error"]
