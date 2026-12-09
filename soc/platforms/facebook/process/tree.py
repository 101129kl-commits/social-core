"""階層樹、#tag 與輸出(tree.md / tree.json),與網站無關。"""
import json
import re
from dataclasses import asdict
from pathlib import Path

from ..read.scraper.models import NO_GROUP, Post, norm_hash, slug


def build_tree(posts: list[Post], topic_order: list[str], groups: dict | None = None) -> dict:
    tree = {t: {} for t in topic_order}
    for gid, gi in (groups or {}).items():
        for t in gi["topics"]:
            tree.setdefault(t, {}).setdefault(gid, {"name": gi["name"], "info": gi["info"], "posts": []})
    for p in posts:
        for t in p.topics:
            key = p.group_id or NO_GROUP
            g = tree.setdefault(t, {}).setdefault(key, {"name": p.group_name or key, "info": "", "posts": []})
            if p.group_name and g["name"] == key:
                g["name"] = p.group_name
            g["posts"].append(p)
    return tree


def tags_for(p: Post) -> list[str]:
    tags = [f"#T_{slug(t)}" for t in p.topics]
    if p.group_id:
        tags.append(f"#G_{slug(p.group_id)}")
    if p.author:
        tags.append(f"#A_{slug(p.author)}")
    tags.append(f"#U_{norm_hash(p.content or p.text)}")
    tags += [f"#h_{slug(h)}" for h in p.hashtags]
    return tags


def comment_tags(c: dict) -> list[str]:
    tags = [f"#A_{slug(c['author'])}"] if c.get("author") else []
    tags.append(f"#U_{norm_hash(c['text'])}")
    tags += [f"#h_{slug(h)}" for h in c.get("hashtags", [])]
    return tags


def nest_comments(comments: list[dict]) -> list[dict]:
    """扁平留言 -> 巢狀:每則留言多一個 replies 清單。找不到母留言的回覆視為頂層。"""
    by_id = {c["id"]: {**c, "replies": []} for c in comments}
    top = []
    for c in comments:
        node = by_id[c["id"]]
        parent = by_id.get(c.get("parent", ""))
        (parent["replies"] if parent else top).append(node)
    return top


def render_comments(comments: list[dict], prefix: str) -> list[str]:
    lines = []

    def walk(c, pre, last, label):
        snippet = re.sub(r"\s+", " ", c["text"])[:40]
        lines.append(f"{pre}{'└─' if last else '├─'} {label}: {c['author']}: {snippet} {' '.join(comment_tags(c))}")
        kids = c["replies"]
        for i, k in enumerate(kids):
            walk(k, pre + ("   " if last else "│  "), i == len(kids) - 1, "回覆")

    top = nest_comments(comments)
    for i, c in enumerate(top):
        walk(c, prefix, i == len(top) - 1, "留言")
    return lines


def render(tree: dict, group_label: str = "團體") -> str:
    out = []
    for topic, groups in tree.items():
        out.append(f"{topic} #T_{slug(topic)}")
        items = list(groups.items())
        for gi, (gid, g) in enumerate(items):
            last_g = gi == len(items) - 1
            out.append(f"{'└─' if last_g else '├─'} {group_label}: {g['name']} #G_{slug(gid)}" + (f"  ({g['info']})" if g.get("info") else ""))
            ps = sorted(g["posts"], key=lambda x: x.id)
            trunk = "   " if last_g else "│  "
            for pi, p in enumerate(ps):
                last_p = pi == len(ps) - 1
                snippet = re.sub(r"\s+", " ", p.content or p.text)[:40]
                out.append(f"{trunk}{'└─' if last_p else '├─'} 貼文: {snippet} {'<' + p.url + '> ' if p.url else ''}{' '.join(tags_for(p))}")
                out.extend(render_comments(p.comments, trunk + ("   " if last_p else "│  ")))
        out.append("")
    return "\n".join(out)


def tag_index(posts: list[Post]) -> dict:
    idx: dict[str, list[str]] = {}
    for p in posts:
        for t in tags_for(p):
            idx.setdefault(t, []).append(p.id)
        for c in p.comments:
            for t in comment_tags(c):
                idx.setdefault(t, []).append(f"{p.id}/{c['id']}")
    return {t: ids for t, ids in sorted(idx.items()) if len(ids) > 1 or t.startswith(("#T_", "#G_"))}


def post_json(p: Post) -> dict:
    d = asdict(p)
    d["comments"] = [_with_tags(c) for c in nest_comments(p.comments)]
    d["tags"] = tags_for(p)
    return d


def _with_tags(c: dict) -> dict:
    return {**c, "tags": comment_tags(c), "replies": [_with_tags(r) for r in c["replies"]]}


def export(out: Path, topics_order: list[str], posts: list[Post], group_label: str = "團體", site: str = ""):
    gp = out / "groups.jsonl"
    groups = {d["id"]: d for d in map(json.loads, gp.read_text(encoding="utf-8").splitlines())} if gp.exists() else {}
    tree = build_tree(posts, topics_order, groups)
    (out / "tree.md").write_text(render(tree, group_label), encoding="utf-8")
    (out / "tree.json").write_text(json.dumps({
        "site": site,
        "tree": {t: {g: {"name": v["name"], "info": v.get("info", ""), "posts": [post_json(p) for p in v["posts"]]}
                     for g, v in gs.items()} for t, gs in tree.items()},
        "tag_index": tag_index(posts),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    n_c = sum(len(p.comments) for p in posts)
    print(f"已輸出 {out / 'tree.md'}、{out / 'tree.json'}(貼文 {len(posts)} 筆,留言/回覆 {n_c} 則)")
