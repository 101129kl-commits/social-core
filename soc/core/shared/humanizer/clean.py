"""Rule-based text cleaning for Facebook posts/comments (research §3.3).

Removes: markdown residue, curly quotes/em-dashes (LLM tells), invisible
characters (zero-width, BOM, NBSP, soft hyphen, bidi marks, C0 controls).
Facebook's composer does not render markdown, so asterisks show literally.
"""

import re

# Zero-width / format / bidi / soft-hyphen characters to strip entirely.
_STRIP_CHARS = {
    "\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u00ad",
    "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
    "\u2066", "\u2067", "\u2068", "\u2069",
    "\u2061", "\u2062", "\u2063", "\u2064",
}

# Exotic spaces -> plain space (keep \u3000 ideographic space out: CJK input
# methods produce it legitimately at line starts; map it too, it is invisible).
_SPACE_MAP = {
    "\u00a0": " ", "\u2007": " ", "\u202f": " ",
    "\u2000": " ", "\u2001": " ", "\u2002": " ", "\u2003": " ",
    "\u2004": " ", "\u2005": " ", "\u2006": " ", "\u2008": " ",
    "\u2009": " ", "\u200a": " ", "\u3000": " ",
}

# Curly quotes -> straight (mobile FB users type " and ').
_QUOTE_MAP = {
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"',
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
}

_DASH_MAP = {
    "\u2014": "--",   # em dash -> double hyphen (mobile habit)
    "\u2013": "-",    # en dash -> hyphen
    "\u2015": "--",
    "\u2010": "-", "\u2011": "-", "\u2012": "-",
    "\u2212": "-",    # minus sign
}

_LINK_MD = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_TABLE_SEP = re.compile(r"^\s*\|?[\s:|-]*-{2,}[\s:|-]*\|?\s*$")


def _strip_control(text: str) -> str:
    out = []
    for ch in text:
        if ch in _STRIP_CHARS:
            continue
        if ch in _SPACE_MAP:
            out.append(" ")
            continue
        if ch in _QUOTE_MAP:
            out.append(_QUOTE_MAP[ch])
            continue
        if ch in _DASH_MAP:
            out.append(_DASH_MAP[ch])
            continue
        o = ord(ch)
        if (o < 32 and ch not in "\n\t") or o == 0x7F:
            continue
        out.append(ch)
    return "".join(out)


def _strip_markdown(text: str) -> str:
    # headings at line start
    text = re.sub(r"(?m)^#{1,6}\s+", "", text)
    # bold / italic / strikethrough / inline code
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text, flags=re.S)
    text = re.sub(r"(?<!\w)__(.+?)__(?!\w)", r"\1", text, flags=re.S)
    text = re.sub(r"(?<!\w)\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"\1", text, flags=re.S)
    text = re.sub(r"(?<!\w)~{2}(.+?)~{2}(?!\w)", r"\1", text, flags=re.S)
    text = re.sub(r"`{1,3}([^`]+)`{1,3}", r"\1", text, flags=re.S)
    # markdown links: "[text](url)" -> "text url" (humans paste bare links)
    def _link(m):
        label, url = m.group(1).strip(), m.group(2).strip()
        return url if label == url else f"{label} {url}"
    text = _LINK_MD.sub(_link, text)
    # drop markdown table separator rows
    lines = [ln for ln in text.split("\n") if not _TABLE_SEP.match(ln)]
    return "\n".join(lines)


def clean(text: str) -> str:
    """Normalize LLM output into something a human could have typed."""
    text = _strip_control(text)
    text = text.replace("\u2026", "...")  # ellipsis char -> three dots
    text = _strip_markdown(text)
    # trim trailing spaces per line, collapse 3+ blank lines, strip ends
    lines = [ln.rstrip() for ln in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
