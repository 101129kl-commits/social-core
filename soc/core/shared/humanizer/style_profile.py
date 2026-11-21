"""Mine the account's own comment history into a style profile (research §6.1:
"Mine your own history... Prompt with that profile, not with 'write a friendly
comment'"). Flawless international English is a false-positive magnet (§3.4).
"""

import json
import math
import re

EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u2190-\u21FF]")
_INTERJECTIONS = ["haha", "lol", "lmao", "wtf", "idk", "btw", "omg",
                  "哈哈哈", "欸", "痾", "QQ", "耶", "嗚"]
_SENT_SPLIT = re.compile(r"(?<=[。．！!？?\n])\s*|(?<=[.!?])\s+")


def _rate(texts, pred):
    if not texts:
        return 0.0
    return sum(1 for t in texts if pred(t)) / len(texts)


def _mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def _stdev(xs):
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def analyze(texts):
    """texts: list of strings (the account's past posts/comments)."""
    texts = [t for t in texts if t and t.strip()]
    lens = [len(t) for t in texts]
    sents = [[s.strip() for s in _SENT_SPLIT.split(t) if s.strip()]
             for t in texts]
    all_sent_lens = [len(s) for ss in sents for s in ss]
    joined = "\n".join(texts)
    burst = _stdev([_stdev([len(s) for s in ss]) for ss in sents if len(ss) >= 2])
    return {
        "n": len(texts),
        "mean_len": round(_mean(lens), 1),
        "median_len": sorted(lens)[len(lens) // 2] if lens else 0,
        "p90_len": sorted(lens)[int(0.9 * (len(lens) - 1))] if lens else 0,
        "mean_sent_len": round(_mean(all_sent_lens), 1),
        "burstiness": round(burst, 1),
        "emoji_rate": round(_rate(texts, lambda t: bool(EMOJI_RE.search(t))), 3),
        "exclaim_rate": round(_rate(texts, lambda t: "!" in t or "！" in t), 3),
        "question_rate": round(_rate(texts, lambda t: "?" in t or "？" in t), 3),
        "terminal_period_rate": round(
            _rate(texts, lambda t: t.strip().endswith((".", "。"))), 3),
        "double_hyphen_count": joined.count("--"),
        "em_dash_count": joined.count("\u2014"),
        "curly_quote_count": len(re.findall(r"[\u201c\u201d\u2018\u2019]", joined)),
        "ellipsis_count": joined.count("...") + joined.count("…"),
        "interjections": {w: joined.lower().count(w) for w in _INTERJECTIONS
                          if joined.lower().count(w)},
        "allcaps_word_rate": round(_rate(
            texts, lambda t: any(w.isupper() and len(w) > 1
                                 for w in re.findall(r"[A-Za-z]+", t))), 3),
    }


def to_prompt(profile):
    """Prompt snippet telling the AI how THIS account writes."""
    dash = "double hyphen --" if profile.get("double_hyphen_count", 0) >= \
        profile.get("em_dash_count", 0) else "em dash \u2014"
    quotes = ('straight " and \''
              if profile.get("curly_quote_count", 0) == 0 else "curly quotes")
    lines = [
        f"Write like this account (profiled from {profile.get('n', 0)} past texts):",
        f"- typical length ~{profile.get('median_len', 90)} chars "
        f"(mean {profile.get('mean_len', 90)}, p90 {profile.get('p90_len', 150)}); "
        f"comments must stay short, mix very short fragments with longer sentences",
        f"- punctuation: use {dash}, {quotes}; ellipsis used "
        f"{profile.get('ellipsis_count', 0)} times historically",
        f"- emoji in {profile.get('emoji_rate', 0.1):.0%} of texts; "
        f"exclamation in {profile.get('exclaim_rate', 0.1):.0%}; "
        f"ends with a period {profile.get('terminal_period_rate', 0.5):.0%} of the time",
        f"- questions in {profile.get('question_rate', 0.2):.0%} of texts",
    ]
    interj = profile.get("interjections") or {}
    if interj:
        top = ", ".join(f"{w} x{c}" for w, c in
                        sorted(interj.items(), key=lambda kv: -kv[1])[:4])
        lines.append(f"- casual interjections this account actually uses: {top}")
    lines.append("- be messy sometimes, but vary the messiness; never flawless "
                 "international English (that is an AI false-positive zone)")
    return "\n".join(lines)


def save(profile, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(profile, f, ensure_ascii=False, indent=2)


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)
