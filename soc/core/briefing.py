"""Scheduled background briefings: trending topics, news, and local notes.

The scout answers "what is happening in my containers". This module answers a
different question: "what is happening out there that a draft might need to
know about". It is deliberately **not** the scout and **not** a second patrol:

  * sources are declared by the operator (`[[briefing.source]]`), never guessed
    from a platform or discovered by crawling;
  * collection is paced by `[briefing] refresh_every_s` and runs at the start of
    a round, so `watch` repeats it and `step` checks it — one process, one lock,
    one tempo, no background thread;
  * every item carries who fetched it, when, and where it came from; the prompt
    shows the age and says plainly that the list is background, not perception;
  * a source that fails is reported by name and keeps its old items only until
    `ttl_s`; nothing is invented to fill the hole.

Three source kinds ship, all offline-testable:

    rss    RSS 2.0 / Atom (the news and "trending" shape)
    json   a JSON document whose item list and fields are named by dotted paths
    file   a local JSONL / text file (notes a human or another tool maintains)

The prompt block is what an outside model sees. It never contains URLs (a model
handed a link tends to paste it into a comment) and it never claims the model
"just saw" anything. The structured items in the work order keep the URL and
source for the operator and for `briefing show`.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from .util import parse_ts, trunc

KINDS = ("rss", "json", "file")
FILE_FORMATS = ("jsonl", "text")

#: One GET per configured feed, no cookies, no auth, and a UA that says what
#: this is. A source URL is operator-owned: if it redirects to a login page,
#: that page simply fails to parse and the source is reported by name.
USER_AGENT = ("social-core/3.0 briefing (+local; one GET per configured source)")
DEFAULT_MAX_BYTES = 1_500_000

#: Query parameters that identify a campaign, not an article. Dropping them is
#: what lets the same story arriving from two feeds collapse into one line.
TRACKING = {"fbclid", "gclid", "igshid", "mc_cid", "mc_eid", "ref", "ref_src",
            "cmp", "smid", "share"}


class BriefingError(RuntimeError):
    """A source that cannot be collected or parsed, said in one line."""


class SourceError(BriefingError):
    """One source failed; the others in the same refresh still run."""


# ------------------------------------------------------------------ text
class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


_TIGHT = re.compile(
    r"(?<=[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef])\s+"
    r"|\s+(?=[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef])")
_PUNCT = re.compile(r"\s+([，。、！？；：）」』】])")
_URL = re.compile(
    r"(?:https?://|www\.)"
    r"[^\s\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]+",
    re.IGNORECASE)


def no_urls(value):
    """Drop link-shaped text from a prompt line.

    The block contract is "no URLs": a model handed a link tends to paste it
    into a comment, and the operator never agreed to advertise a feed. Stored
    items keep the URL for `briefing show`; only the prompt copy loses it.
    """
    text = _URL.sub("", str(value or ""))
    return re.sub(r"\s{2,}", " ", text).strip()


def text_of(value, limit=280):
    """Plain text from an RSS description or a JSON field.

    Feeds routinely put HTML in `<description>`; handing that to a drafting
    prompt is how a model learns to emit markup. Tags are stripped here, not by
    the model. Entity references are resolved by HTMLParser.

    Inline tags leave a space where the tag was (`留意<b>豪雨</b>` became
    `留意 豪雨 `), which is right for English and wrong for Chinese: the
    summary then reads like it was typed by someone who does not speak it.
    Whitespace next to a CJK character or before CJK punctuation is therefore
    removed after the tags are gone.
    """
    if value is None:
        return ""
    raw = str(value)
    had_tags = "<" in raw and ">" in raw
    if had_tags:
        p = _TextExtractor()
        try:
            p.feed(raw)
            raw = " ".join(p.parts)
        except Exception:
            pass
    raw = re.sub(r"\s+", " ", raw).strip()
    if had_tags:
        raw = _PUNCT.sub(r"\1", _TIGHT.sub("", raw))
    return trunc(raw, int(limit))


def norm_url(url):
    """A stable identity for an article URL (tracking params dropped)."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        p = urlsplit(raw)
    except ValueError:
        return raw.lower()
    if not p.scheme or not p.netloc:
        return raw.lower()
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if k.lower() not in TRACKING and not k.lower().startswith("utm_")]
    path = p.path.rstrip("/") or "/"
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), path,
                       urlencode(query), ""))


def item_key(title, url):
    """Dedupe key inside one source: URL if there is one, else the title."""
    basis = norm_url(url) or ("title:" + re.sub(r"\s+", " ", str(title or ""))
                              .strip().lower())
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]


def _local(tag):
    return str(tag).rsplit("}", 1)[-1].lower()


def _children(el, *names):
    wanted = {n.lower() for n in names}
    return [c for c in list(el) if _local(c.tag) in wanted]


def _first_text(el, *names):
    for c in _children(el, *names):
        text = "".join(c.itertext()).strip()
        if text:
            return text
    return ""


def _date_value(value):
    """Epoch seconds from RFC 822, ISO 8601, or an epoch number. 0 = unknown."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = float(value)
        if v > 1e12:                       # milliseconds (some JSON APIs)
            v /= 1000.0
        return v if v > 0 else 0.0
    s = str(value).strip()
    if not s:
        return 0.0
    if re.fullmatch(r"\d{9,13}(\.\d+)?", s):
        v = float(s)
        return v / 1000.0 if v > 1e12 else v
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            from datetime import timezone
            dt = dt.replace(tzinfo=timezone.utc)
        return float(dt.timestamp())
    except Exception:
        pass
    try:
        return float(parse_ts(s))
    except Exception:
        return 0.0


# ----------------------------------------------------------------- parsers
def parse_rss(data, source_name="rss"):
    """RSS 2.0 / Atom bytes -> [{title,url,summary,published_at}]."""
    raw = bytes(data)
    low = raw.lower()
    # ElementTree does expand internal entities; a feed has no business
    # declaring a DTD, and refusing it removes the billion-laughs class
    # entirely instead of relying on a parser limit.
    if b"<!doctype" in low or b"<!entity" in low:
        raise SourceError("refusing XML with a DOCTYPE/ENTITY declaration "
                          "(feeds do not need one; entity expansion is not a "
                          "feature here)")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise SourceError(f"not valid XML: {e}") from e
    out = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title = text_of(_first_text(el, "title"), 200)
        url = ""
        for c in _children(el, "link"):
            href = (c.get("href") or "").strip()
            rel = (c.get("rel") or "").strip().lower()
            if href and rel in ("", "alternate"):
                url = href
                break
            if not href and (c.text or "").strip():
                url = c.text.strip()
                break
        if not url:
            url = _first_text(el, "guid", "id")
        summary = text_of(_first_text(el, "description", "summary", "content",
                                      "encoded"), 320)
        published = _date_value(_first_text(el, "pubdate", "published",
                                            "updated", "date"))
        if not title and not url:
            continue
        out.append({"title": title or trunc(url, 120), "url": url,
                    "summary": summary, "published_at": published,
                    "score": 0.0})
    return out


def path_get(obj, path):
    cur = obj
    for part in str(path or "").split("."):
        if not part:
            continue
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def parse_json(data, source):
    """A JSON document -> items, using the source's dotted field paths."""
    try:
        doc = json.loads(bytes(data).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise SourceError(f"not valid JSON: {e}") from e
    if isinstance(doc, list):
        # a bare array is a list already; no path to walk
        items = doc
    else:
        items = path_get(doc, source.get("items_path") or "items")
        if items is None and isinstance(doc, dict):
            items = doc.get("items")
    if not isinstance(items, list):
        raise SourceError(
            f"items_path {source.get('items_path')!r} did not name a list "
            f"(got {type(items).__name__})")
    out = []
    for row in items:
        if not isinstance(row, dict):
            continue
        title = text_of(path_get(row, source.get("title_path") or "title"),
                        200)
        url = str(path_get(row, source.get("url_path") or "url") or "").strip()
        summary = text_of(path_get(row,
                                    source.get("summary_path") or "summary"),
                          320)
        published = _date_value(path_get(
            row, source.get("published_path") or "published"))
        score = path_get(row, source.get("score_path") or "score")
        try:
            score = float(score)
        except (TypeError, ValueError):
            score = 0.0
        if not title and not url:
            continue
        out.append({"title": title or trunc(url, 120), "url": url,
                    "summary": summary, "published_at": published,
                    "score": score})
    return out


def parse_text(data, source_name="file", published_at=0.0):
    """Free text -> one item per paragraph.

    A notes file is how a human (or another tool) hands the drafting model
    background that is not a feed: "this month the community is arguing about
    X". The first line is the headline, the paragraph is the summary. Nothing
    is inferred and no date is invented: the caller passes the file's mtime or 0.

    A markdown heading is the headline of the paragraph that follows it, not a
    story of its own. The first version treated a heading-only block as a
    section title to skip, which silently dropped the title and kept the body —
    the opposite of what the file says.
    """
    text = bytes(data).decode("utf-8", errors="replace")
    out = []
    pending = ""

    def add(title, body_lines):
        title = trunc(str(title or "").strip(), 120)
        if not title:
            return
        summary = text_of(" ".join(body_lines), 320)
        out.append({"title": title, "url": "", "summary": summary,
                    "published_at": float(published_at or 0), "score": 0.0})

    for block in re.split(r"\n\s*\n", text):
        block = block.strip()
        if not block:
            continue
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        if len(lines) == 1 and lines[0].startswith("#"):
            if pending:
                add(pending, [])
            pending = lines[0].lstrip("# ").strip()
            continue
        cleaned = [ln.lstrip("# ").strip() for ln in lines]
        if pending and not lines[0].startswith("#"):
            add(pending, cleaned)
        elif lines[0].startswith("#"):
            if pending:
                # A lone heading was waiting for a body; the next block starts
                # a new heading instead, so the old section ends title-only.
                # Keeping the old title while dropping the new heading (the
                # first version) silently lost a headline.
                add(pending, [])
            add(cleaned[0], cleaned[1:])
        else:
            add(cleaned[0], cleaned[1:])
        pending = ""
    if pending:
        add(pending, [])
    return out


def parse_file(path, source, now=None):
    """Read one `file` source. JSONL rows use the same dotted field paths."""
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as e:
        raise SourceError(f"cannot read {p}: {e}") from e
    fmt = str(source.get("format") or "").lower()
    if not fmt:
        fmt = "text" if p.suffix.lower() in (".md", ".txt", ".markdown") \
            else "jsonl"
    published = p.stat().st_mtime
    if fmt == "text":
        return parse_text(raw, source.get("name") or p.name, published)
    if fmt != "jsonl":
        raise SourceError(f"file format {fmt!r} is not one of "
                          f"{', '.join(FILE_FORMATS)}")
    out = []
    text = raw.decode("utf-8-sig", errors="replace")
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        if not line.startswith("{"):
            raise SourceError(f"{p}: line {n} is not a JSON object")
        try:
            row = json.loads(line)
        except json.JSONDecodeError as e:
            raise SourceError(f"{p}: line {n}: {e}") from e
        if not isinstance(row, dict):
            raise SourceError(f"{p}: line {n} is not a JSON object")
        title = text_of(path_get(row, source.get("title_path") or "title"),
                        200)
        url = str(path_get(row, source.get("url_path") or "url") or "").strip()
        summary = text_of(path_get(row,
                                    source.get("summary_path") or "summary"),
                          320)
        when = _date_value(path_get(
            row, source.get("published_path") or "published"))
        score = path_get(row, source.get("score_path") or "score")
        try:
            score = float(score)
        except (TypeError, ValueError):
            score = 0.0
        if not title and not url:
            continue
        out.append({"title": title or trunc(url, 120), "url": url,
                    "summary": summary,
                    "published_at": when or float(published or 0),
                    "score": score})
    return out

# ------------------------------------------------------------------ fetch
def fetch_url(url, timeout_s=10.0, max_bytes=DEFAULT_MAX_BYTES, headers=None):
    """One plain GET, size-capped, no cookies.

    `headers` is additive (a JSON search endpoint may need an API key); the
    default request carries no auth at all. Redirects are followed (feeds
    move), but a redirect to a login page is just a page that fails to parse;
    nothing here logs in or accepts a cookie.

    The size cap is checked before parsing, and `Accept-Encoding: identity`
    is set on purpose: urllib does not decompress gzip, and a feed that
    silently arrives compressed would otherwise parse as binary garbage.
    """
    text = str(url or "")
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https"):
        raise SourceError(f"{text!r} is not an http(s) URL; rss/json sources "
                          f"are fetched over the network, file sources use "
                          f"`path`")
    from urllib.error import HTTPError, URLError
    head = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/atom+xml, "
                  "application/json, application/xml, text/xml, */*;q=0.5",
        "Accept-Encoding": "identity",
    }
    head.update(dict(headers or {}))
    req = Request(text, headers=head)
    try:
        with urlopen(req, timeout=float(timeout_s)) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status >= 400:
                raise SourceError(f"HTTP {status} from {parts.netloc}")
            data = resp.read(int(max_bytes) + 1)
    except HTTPError as e:
        raise SourceError(f"HTTP {e.code} from {parts.netloc}: {e.reason}") \
            from e
    except URLError as e:
        raise SourceError(f"cannot reach {parts.netloc}: {e.reason}") from e
    except Exception as e:
        raise SourceError(f"fetch failed: {type(e).__name__}: {e}") from e
    if len(data) > int(max_bytes):
        raise SourceError(f"response larger than {int(max_bytes)} bytes "
                          f"(raise the limit by choosing a smaller feed, not "
                          f"by trusting an unbounded download)")
    return data


def _resolve_path(cfg, raw):
    p = Path(str(raw or ""))
    if p.is_absolute():
        return p
    # A deployment's own notes usually sit next to its config; a repo-shipped
    # fixture sits under the repo root. Check both, in that order, and report
    # the config-relative path when neither exists (that is where a person
    # looking at this config would expect to create it).
    config_dir = Path(cfg.paths.config).parent
    repo = Path(cfg.paths.repo)
    for base in (config_dir, repo):
        cand = base / p
        if cand.exists():
            return cand
    return config_dir / p


def _collect(cfg, source, now, fetch, timeout_s, max_bytes):
    kind = str(source.get("kind") or "")
    if kind == "file":
        return parse_file(_resolve_path(cfg, source.get("path")), source, now)
    if kind not in ("rss", "json"):
        raise SourceError(f"unknown source kind {kind!r} "
                          f"(known: {', '.join(KINDS)})")
    data = fetch(source.get("url"), timeout_s, max_bytes)
    if kind == "rss":
        return parse_rss(data, source.get("name") or "rss")
    return parse_json(data, source)


# ---------------------------------------------------------------- storage
def _health(st):
    rows = st._all("SELECT * FROM briefing_sources")
    return {r["name"]: r for r in rows}


def _attempt(st, source, now):
    st._run(
        "INSERT INTO briefing_sources(name,kind,url,last_attempt) "
        "VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
        "kind=excluded.kind, url=excluded.url, "
        "last_attempt=excluded.last_attempt",
        (source["name"], source.get("kind") or "",
         source.get("url") or source.get("path") or "", now))


def _finish(st, source, now, ok, error, items, new):
    st._run(
        "INSERT INTO briefing_sources(name,kind,url,last_attempt,last_ok,"
        "last_error,last_items,last_new) VALUES(?,?,?,?,?,?,?,?) "
        "ON CONFLICT(name) DO UPDATE SET last_ok=excluded.last_ok, "
        "last_error=excluded.last_error, last_items=excluded.last_items, "
        "last_new=excluded.last_new",
        (source["name"], source.get("kind") or "",
         source.get("url") or source.get("path") or "", now,
         now if ok else 0, "" if ok else str(error or "failed")[:500],
         int(items or 0), int(new or 0)))


def _store(st, source, items, now):
    """Upsert one source's items; return (new_count, kept_count)."""
    name = source["name"]
    weight = float(source.get("weight") or 1.0)
    new = kept = 0
    for it in items:
        title = trunc(str(it.get("title") or "").strip(), 200)
        url = str(it.get("url") or "").strip()
        if not title and not url:
            continue
        key = item_key(title, url)
        seen = st._one("SELECT id FROM briefing_items WHERE source=? AND "
                       "item_key=?", (name, key))
        published = float(it.get("published_at") or 0)
        summary = trunc(str(it.get("summary") or "").strip(), 400)
        raw = json.dumps(it, ensure_ascii=False, default=str)
        st._run(
            "INSERT INTO briefing_items(source,item_key,title,url,summary,"
            "published_at,first_seen_at,last_seen_at,weight,raw_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(source,item_key) DO "
            "UPDATE SET title=excluded.title, url=excluded.url, "
            "summary=excluded.summary, "
            "published_at=CASE WHEN excluded.published_at>0 "
            "THEN excluded.published_at ELSE briefing_items.published_at END, "
            "last_seen_at=excluded.last_seen_at, weight=excluded.weight, "
            "raw_json=excluded.raw_json",
            (name, key, title, url, summary, published, now, now, weight, raw))
        kept += 1
        if not seen:
            new += 1
    return new, kept


def _prune(st, keep_s, now):
    if float(keep_s or 0) <= 0:
        return 0
    cur = st._run("DELETE FROM briefing_items WHERE last_seen_at < ?",
                  (now - float(keep_s),))
    return int(getattr(cur, "rowcount", 0) or 0)


# --------------------------------------------------------------- schedule
def _now(value=None):
    return float(value if value is not None else time.time())


def _sources(cfg):
    return [s for s in (getattr(cfg, "briefing_sources", None) or [])
            if s.get("enabled", True)]


def _next_due(cfg, st, now):
    b = dict(getattr(cfg, "briefing", None) or {})
    srcs = _sources(cfg)
    if not b.get("enabled") or not srcs:
        return None
    cadence = float(b.get("refresh_every_s") or 0)
    if cadence <= 0:
        return 0.0
    health = _health(st)
    return max(0.0, min(
        float((health.get(s["name"]) or {}).get("last_attempt") or 0)
        + cadence for s in srcs) - now)


def refresh(cfg, st, *, now=None, force=False, fetch=None):
    """Collect every source that is due; never raise for one bad source."""
    now = _now(now)
    b = dict(getattr(cfg, "briefing", None) or {})
    out = {"enabled": bool(b.get("enabled")), "at": now,
           "refreshed": [], "skipped": [], "errors": [],
           "new_items": 0, "items": 0, "next_due_s": None}
    if not out["enabled"]:
        out["skipped"] = ["disabled"]
        return out
    srcs = _sources(cfg)
    if not srcs:
        out["skipped"] = ["no sources configured"]
        out["next_due_s"] = None
        return out
    cadence = float(b.get("refresh_every_s") or 0)
    health = _health(st)
    due = []
    for s in srcs:
        last = float((health.get(s["name"]) or {}).get("last_attempt") or 0)
        if force or cadence <= 0 or now - last >= cadence:
            due.append(s)
    out["next_due_s"] = _next_due(cfg, st, now)
    if not due:
        out["skipped"] = [s["name"] for s in srcs]
        out["items"] = len(select(cfg, st, now=now))
        return out
    fetch = fetch or fetch_url
    timeout = float(b.get("timeout_s") or 10.0)
    max_bytes = int(b.get("max_bytes") or DEFAULT_MAX_BYTES)
    for source in due:
        _attempt(st, source, now)
        try:
            items = _collect(cfg, source, now, fetch, timeout, max_bytes)
            new, kept = _store(st, source, items, now)
            _finish(st, source, now, True, "", kept, new)
            out["refreshed"].append(source["name"])
            out["new_items"] += new
        except Exception as e:
            msg = (f"{source['name']}: {e}" if isinstance(e, SourceError)
                   else f"{source['name']}: {type(e).__name__}: {e}")
            _finish(st, source, now, False, msg, 0, 0)
            out["errors"].append(msg)
    _prune(st, b.get("keep_s"), now)
    out["items"] = len(select(cfg, st, now=now))
    out["next_due_s"] = _next_due(cfg, st, now)
    return out


def refresh_if_due(cfg, st, now=None):
    """The round's entry point: a briefing failure never fails the round."""
    try:
        return refresh(cfg, st, now=now)
    except Exception as e:
        return {"enabled": True, "at": _now(now), "refreshed": [],
                "skipped": [], "errors": [f"{type(e).__name__}: {e}"],
                "new_items": 0, "items": 0, "next_due_s": None}


# ------------------------------------------------------------------- read
def select(cfg, st, now=None):
    """Fresh items for the prompt, newest first, deduped across sources."""
    now = _now(now)
    b = dict(getattr(cfg, "briefing", None) or {})
    if not b.get("enabled"):
        return []
    srcs = _sources(cfg)
    if not srcs:
        return []
    ttl = float(b.get("ttl_s") or 0)
    if ttl <= 0:
        return []
    by_name = {s["name"]: s for s in srcs}
    rows = st._all("SELECT * FROM briefing_items WHERE last_seen_at >= ?",
                   (now - ttl,))
    groups = {}
    for row in rows:
        source = by_name.get(row["source"])
        if source is None:
            continue
        # Age comes from the article's own date when it has one. An undated
        # item (a trending list, a notes feed) is aged from the last time the
        # source still listed it: using first_seen_at made a still-current
        # trend vanish at ttl_s and never come back, because the row was
        # re-seen but its first sighting never moved.
        ts = float(row["published_at"] or row["last_seen_at"]
                   or row["first_seen_at"] or 0)
        if ts < now - ttl:
            continue
        key = norm_url(row["url"]) or (
            "title:" + re.sub(r"\s+", " ", row["title"] or "").lower())
        weight = float(source.get("weight") or 1.0)
        item = {"source": row["source"], "sources": [row["source"]],
                "title": row["title"] or "", "summary": row["summary"] or "",
                "url": row["url"] or "", "ts": ts, "weight": weight}
        current = groups.get(key)
        if current is None:
            groups[key] = item
            continue
        current["sources"].append(row["source"])
        if (weight, ts) > (current["weight"], current["ts"]):
            keep_sources = current["sources"]
            groups[key] = item
            groups[key]["sources"] = keep_sources
    items = []
    for item in groups.values():
        item["age_s"] = max(0.0, now - item["ts"])
        item["age_h"] = round(item["age_s"] / 3600.0, 1)
        items.append(item)
    items.sort(key=lambda x: (-x["ts"], -x["weight"], x["title"]))
    return items[:max(0, int(b.get("max_items") or 0))]


def _age_text(seconds):
    if seconds < 90:
        return "剛剛"
    minutes = seconds / 60.0
    if minutes < 60:
        return f"{minutes:.0f} 分鐘前"
    hours = minutes / 60.0
    if hours < 36:
        return f"{hours:.1f} 小時前"
    return f"{hours / 24.0:.1f} 天前"


def _local_time(ts, tz):
    try:
        return datetime.fromtimestamp(float(ts), ZoneInfo(str(tz))).strftime(
            "%Y-%m-%d %H:%M")
    except Exception:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")


def prompt_block(cfg, st, now=None):
    """(text, items_used) for the drafting prompt. Empty when disabled."""
    now = _now(now)
    b = dict(getattr(cfg, "briefing", None) or {})
    if not b.get("enabled"):
        return "", []
    items = select(cfg, st, now=now)
    stamp = _local_time(now, cfg.tz)
    head = [f"## 即時背景（工具自動蒐集，{stamp} {cfg.tz}）",
            "這些是公開資料的摘錄，只當背景。不要說你「剛剛看到」或「正在看」，"
            "不要引用清單以外的事實，也不要在回覆裡貼連結；跟眼前內容無關就不要硬提。"]
    if not items:
        text = "\n".join(head + [
            "目前沒有可用的即時背景（尚未抓取、已超過保存期限，或所有來源都"
            "失敗）。不要編造今天的新聞、熱門話題或「現在」發生的事；不知道"
            "就說不知道。"])
        limit = max(0, int(b.get("max_chars") or 0))
        if limit and len(text) > limit:
            text = text[:max(0, limit - 1)] + "…"
        return text, []
    limit = max(0, int(b.get("max_chars") or 0))
    candidates = []
    for item in items:
        title = no_urls(item["title"])
        if not title:
            continue
        line = f"{len(candidates) + 1}. [{item['source']}] {title}"
        summary = no_urls(item["summary"])
        if summary and summary != title:
            line += f" — {summary}"
        line += f"（{_age_text(item['age_s'])}）"
        candidates.append((line, item))

    def render(used):
        # The tail is part of the block, so the cap has to be checked with it
        # already in place. Counting only the item lines let a block that fit
        # "just barely" grow past max_chars the moment the footer was added.
        lines = list(head) + [ln for ln, _ in candidates[:len(used)]]
        omitted = len(candidates) - len(used)
        srcs = sorted({s for item in used for s in item["sources"]})
        tail = f"（共 {len(used)} 則"
        if used:
            tail += f"；最舊 {_age_text(max(i['age_s'] for i in used))}"
        tail += f"；來源：{', '.join(srcs)}）"
        if omitted:
            tail = tail[:-1] + f"；另有 {omitted} 則超出長度上限未列出）"
        lines.append(tail)
        return "\n".join(lines)

    used = []
    for line, item in candidates:
        trial = used + [item]
        if limit and len(render(trial)) > limit:
            break
        used = trial
    text = render(used)
    if limit and len(text) > limit:
        # A cap that only applies to item lines is not a cap: a config smaller
        # than the header would still be paid for on every gen order.
        # Truncation is ugly; overspending a budget silently is worse.
        text = text[:max(0, limit - 1)] + "…"
    return text, used


def for_prompt(cfg, st, now=None):
    """The prompt helper `flow.gen_payload` calls. Never raises."""
    try:
        return prompt_block(cfg, st, now=now)
    except Exception as e:
        return ("## 即時背景\n（讀取背景時出錯："
                f"{type(e).__name__}: {no_urls(e)}；不要編造任何時事。）", [])


# ---------------------------------------------------------------- surface
def snapshot(cfg, st, now=None):
    """What `status`, `doctor` and `briefing show` report (no network)."""
    now = _now(now)
    b = dict(getattr(cfg, "briefing", None) or {})
    health = _health(st)
    srcs = _sources(cfg)
    fresh = select(cfg, st, now=now) if b.get("enabled") else []
    out = {"enabled": bool(b.get("enabled")),
           "refresh_every_s": float(b.get("refresh_every_s") or 0),
           "ttl_s": float(b.get("ttl_s") or 0),
           "max_items": int(b.get("max_items") or 0),
           "max_chars": int(b.get("max_chars") or 0),
           "next_due_s": _next_due(cfg, st, now),
           "fresh_items": len(fresh), "sources": [],
           "newest_age_s": None, "oldest_age_s": None, "last_error": ""}
    for source in srcs:
        row = health.get(source["name"]) or {}
        out["sources"].append({
            "name": source["name"], "kind": source.get("kind") or "",
            "target": source.get("url") or source.get("path") or "",
            "weight": float(source.get("weight") or 1.0),
            "last_attempt": float(row.get("last_attempt") or 0),
            "last_ok": float(row.get("last_ok") or 0),
            "last_error": row.get("last_error") or "",
            "last_items": int(row.get("last_items") or 0),
            "last_new": int(row.get("last_new") or 0)})
    if fresh:
        out["newest_age_s"] = min(i["age_s"] for i in fresh)
        out["oldest_age_s"] = max(i["age_s"] for i in fresh)
    out["last_error"] = next((s["last_error"] for s in out["sources"]
                              if s["last_error"]), "")
    return out


def show(cfg, st, now=None):
    """`briefing show`: the snapshot plus the exact items and prompt text."""
    snap = snapshot(cfg, st, now=now)
    items = select(cfg, st, now=now) if snap["enabled"] else []
    snap["items"] = [{"source": i["source"], "sources": i["sources"],
                      "title": i["title"], "summary": i["summary"],
                      "url": i["url"], "age_s": round(i["age_s"]),
                      "age_h": i["age_h"], "ts": i["ts"]} for i in items]
    snap["prompt"] = prompt_block(cfg, st, now=now)[0] if snap["enabled"] else ""
    return snap


def doctor_row(cfg, st, now=None):
    """One `doctor` row: off is honest, empty is red, partial is a warning."""
    now = _now(now)
    b = dict(getattr(cfg, "briefing", None) or {})
    snap = snapshot(cfg, st, now=now)
    if not b.get("enabled"):
        return {"name": "briefing", "ok": True,
                "detail": "off — drafts get no live background; enable "
                          "[briefing] in config.toml when you want it",
                "problems": [], "warnings": [],
                "notes": ["collection is paced by [briefing] refresh_every_s "
                          "and runs at the start of a round, so `watch` repeats "
                          "it; nothing is fetched while it is off"]}
    if not snap["sources"]:
        return {"name": "briefing", "ok": False,
                "detail": "enabled but no [[briefing.source]] is configured",
                "problems": ["[briefing] enabled = true with no sources: "
                             "drafts will be told there is no background; add "
                             "an [[briefing.source]] or turn it off"],
                "warnings": [], "notes": []}
    failing = [s for s in snap["sources"] if s["last_error"]]
    warnings = [f"{s['name']}: {s['last_error']}" for s in failing]
    never = [s for s in snap["sources"] if not s["last_attempt"]]
    if never and len(never) == len(snap["sources"]):
        return {"name": "briefing", "ok": True,
                "detail": (f"enabled with {len(never)} source(s); nothing "
                           f"collected yet — the next round does it"),
                "problems": [], "warnings": [],
                "notes": ["a `@PROG@ step` (or `@PROG@ briefing refresh`) "
                          "collects the first batch; until then drafts are "
                          "told there is no background, not given a guess"]}
    if snap["fresh_items"]:
        detail = (f"{snap['fresh_items']} fresh item(s) from "
                  f"{len(snap['sources'])} source(s); next refresh in "
                  f"{int(snap['next_due_s'] or 0)}s")
        return {"name": "briefing", "ok": True, "detail": detail,
                "problems": [], "warnings": warnings,
                "notes": [] if not failing else
                         ["a failing source keeps its old items until ttl_s; "
                          "the prompt shows their age"]}
    if not failing and any(s["last_ok"] for s in snap["sources"]):
        # A quiet feed (or one whose items are all older than ttl_s) is not a
        # broken deployment. Red here would teach people to ignore red on a
        # slow news day; the prompt already says there is no background.
        return {"name": "briefing", "ok": True,
                "detail": ("enabled; sources fetched OK but no item is inside "
                           "ttl_s"),
                "problems": [],
                "warnings": ["drafts are told there is no fresh background; "
                             "check ttl_s and the item dates if that is "
                             "unexpected"],
                "notes": ["the last successful fetch is kept even when it "
                          "returned nothing new"]}
    problems = []
    for s in snap["sources"]:
        why = s["last_error"] or ("no item inside ttl_s" if s["last_attempt"]
                                  else "never fetched")
        problems.append(f"{s['name']}: {why}")
    return {"name": "briefing", "ok": False,
            "detail": "enabled, but no fresh item is available for drafts",
            "problems": problems + ["run `@PROG@ briefing refresh` and read the "
                                    "per-source errors; if the site is down, "
                                    "the prompt will say there is no background "
                                    "instead of inventing one"],
            "warnings": [], "notes": []}

