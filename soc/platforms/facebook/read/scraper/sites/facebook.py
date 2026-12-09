"""Facebook 引擎:以 Playwright 慢速搜尋貼文與團體,必要時進入貼文取內文與留言。

階層:topic > 團體 > 貼文 > 留言 > 回覆。需要登入 session(state/facebook.json)。
"""
import hashlib
import json
import random
import re
import sys
import time
import traceback
from dataclasses import asdict
from pathlib import Path
from urllib.parse import quote

from soc.core.util import parse_ts

from ..models import HASHTAG_RE, Post, slug
from .base import SiteEngine

GROUP_RE = re.compile(r"/groups/([^/?#]+)")
POST_ID_RE = re.compile(r"/(?:posts|permalink)/(pfbid\w+|\d+)|story_fbid=(pfbid\w+|\d+)|/(?:reel|videos)/(\d+)")
BLOCK_HINTS = ("checkpoint", "captcha", "/login", "login.php", "temporarily blocked", "暫時被封鎖")


# 貼文卡片內:團體、hashtag、貼文 id(photo 連結的 set=pcb.<id>)
JS_CARD = r"""(card) => {
  const o = {gid: "", gname: "", user: "", tags: [], pcb: "", dt: "", tl: [], tu: []};
  const push = (s) => { s = (s || "").trim(); if (s && o.tl.length < 6 && !o.tl.includes(s)) o.tl.push(s); };
  for (const a of card.querySelectorAll('a[href]')) {
    const h = a.href, t = (a.innerText || "").trim();
    let m = h.match(/\/groups\/(\d+)\/?(\?|$)/);
    if (m) { if (!o.gid) o.gid = m[1]; if (o.gid === m[1] && !o.gname && t) o.gname = t; }
    if (/\/groups\/\d+\/user\/\d+/.test(h) && t && !o.user) o.user = t;
    if (h.includes('/hashtag/') && t) o.tags.push(t.replace(/^#/, ''));
    m = h.match(/set=pcb\.(\d+)/);
    if (m && !o.pcb) o.pcb = m[1];
    // 時間戳來源(dt=絕對、tl=相對文字、tu=帶時間參數的連結)。都只是讀已在頁面上的元素:
    // 連結的 title/aria-label 常寫著「3 小時前」,帶 story_ts/utime/timestamp 的連結是絕對時間。
    if (/[?&](story_ts|utime|timestamp)=/i.test(h) && o.tu.length < 4) o.tu.push(h);
    push(a.getAttribute("title") || a.getAttribute("aria-label") || "");
  }
  for (const el of card.querySelectorAll('time')) {
    const d = (el.getAttribute('datetime') || "").trim();
    if (d && !o.dt) o.dt = d;
    push(el.getAttribute("title")); push(el.getAttribute("aria-label")); push(el.innerText);
  }
  if (!o.dt) {
    for (const el of card.querySelectorAll('[data-timestamp], [data-utime], [data-time]')) {
      const d = (el.getAttribute('data-timestamp') || el.getAttribute('data-utime') || el.getAttribute('data-time') || "").trim();
      if (/^\d{9,13}$/.test(d)) { o.dt = d; break; }
    }
  }
  if (!o.tl.length) {  // 卡片沒有 <time> 元素時,退而取文字裡那一行「3 小時前」
    for (const l of (card.innerText || "").split("\n")) {
      const s = (l || "").trim();
      if (/^\d+\s*(秒|分鐘|分|小時|天|週|個月|年|s|m|h|d|w|y|mins?|hrs?)(\s*(前|ago))?$/i.test(s)) { push(s); break; }
    }
  }
  return o;
}"""

# 搜尋結果頂部的「社團」卡片(不在任何貼文卡片內)
JS_GROUPS = r"""() => {
  const out = [], seen = new Set();
  for (const a of document.querySelectorAll('a[href*="/groups/"]')) {
    if (a.closest('[aria-posinset]')) continue;
    const m = a.href.match(/\/groups\/(\d+)\/?(\?|$)/), t = (a.innerText || "").trim();
    if (!m || !t || seen.has(m[1])) continue;
    seen.add(m[1]);
    let info = "", el = a;
    for (let i = 0; i < 6 && el; i++) {
      el = el.parentElement;
      if (el && /位成員|members/.test(el.innerText || "")) {
        info = (el.innerText.split("\n").find(l => /位成員|members/.test(l)) || "").trim();
        break;
      }
    }
    out.push({id: m[1], name: t, info: info});
  }
  return out;
}"""


# ----------------------------------------------------------------- 留言擷取用常數
# 留言區的 aria-label 文字會隨語系變動,下面的規則是依經驗寫的,改版時請先調這裡。
RX_COMMENT = "(Comment by|Reply by|留言|回覆|回复)"
RX_REPLY = "(Reply by|回覆|回复)"
MORE_CONTENT = re.compile(r"查看更多|顯示更多|See more")
# 有些「查看更多」不是 role=button 的元素,退而用文字比對:整個元素的文字只能是它(可帶前面的省略號)
MORE_CONTENT_EXACT = re.compile(r"^\s*(…|\.\.\.|⋯)?\s*(查看更多|顯示更多|See more)\s*$")
# 貼文彈窗:裡面有貼文內文或留言的 dialog(排除 cookie 提示等不相干的 dialog)
DIALOG_SEL = '[role="dialog"]:has([data-ad-rendering-role="story_message"]), [role="dialog"]:has([role="article"])'
# 留言按鈕:真正能點的是帶 aria-label 的 role=button(「回應XXX的貼文,83則留言」);
# data-ad-rendering-role="comment_button" 只是它裡面一個沒有大小的空 div,直接點它會因「不可見」而失敗。
COMMENT_BTN_SELECTORS = (
    '[role="button"]:has([data-ad-rendering-role="comment_button"])',
    '[role="button"][aria-label^="回應"]',
    '[role="button"][aria-label*="則留言"]',
    '[role="button"][aria-label="留言"]',
    '[role="button"][aria-label*="omment" i]',
)
MORE_COMMENTS = re.compile(r"查看更多留言|查看先前的留言|查看其他.*留言|View more comments|View previous comments")
MORE_REPLIES = re.compile(r"則回覆|查看全部.*回覆|查看.*回覆|repl(y|ies)")
NOISE_LINE = re.compile(
    r"^(讚|回覆|分享|編輯過|已編輯|作者|粉絲專頁|超級粉絲|Like|Reply|Share|Edited|Author|Top fan|·|…|"
    r"\d+(\.\d+)?[萬KkMm]?|\d+\s*(秒|分鐘|分|小時|天|週|個月|年|s|m|h|d|w|y|mins?|hrs?))$")
TIME_LINE = re.compile(r"^\d+\s*(秒|分鐘|分|小時|天|週|個月|年|s|m|h|d|w|y|mins?|hrs?)\s*(前|ago)?$")

# 貼文自己的時間戳(契約 §1 要的絕對時間;爬取時間是 collected_at,另一回事)。
# 下面是讀取用的 JS 與判讀用的 Python:只讀已渲染的元素,不開頁面、不捲、不點,
# 所以請求行為一字不變。讀不到就宁可不寫 ts,讓 db_writer 照實拒絕(no_absolute_ts)。
JS_VIEW_TS = r"""(root, arg) => {
  const rx = new RegExp(arg.rx, "i");
  const o = {dt: "", tl: []};
  const inComment = (el) => {
    const a = el.closest ? el.closest('[role="article"][aria-label]') : null;
    return !!(a && rx.test(a.getAttribute("aria-label") || ""));
  };
  const push = (s) => { s = (s || "").trim(); if (s && o.tl.length < 8 && !o.tl.includes(s)) o.tl.push(s); };
  for (const t of root.querySelectorAll('time')) {
    if (inComment(t)) continue;            // 留言的時間不是貼文的時間
    const d = (t.getAttribute('datetime') || "").trim();
    if (d && !o.dt) o.dt = d;
    push(t.getAttribute("title")); push(t.getAttribute("aria-label")); push(t.innerText);
  }
  if (!o.dt) {
    for (const el of root.querySelectorAll('[data-timestamp], [data-utime], [data-time]')) {
      if (inComment(el)) continue;
      const d = (el.getAttribute('data-timestamp') || el.getAttribute('data-utime') || el.getAttribute('data-time') || "").trim();
      if (/^\d{9,13}$/.test(d)) { o.dt = d; break; }
    }
  }
  return o;
}"""

URL_TS_RE = re.compile(r"[?&](story_ts|utime|timestamp)=(\d{9,13})")
# 網址上的絕對時間參數。db_writer 還接受寬鬆的 t=,引擎不自取這個來源:搜尋頁的
# ?t= 什麼都可能,把它當成日期等於憑空造一個時間。
_EPOCH_MS_RE = re.compile(r"^\d{12,14}$")        # parse_ts 只認秒,毫秒先換算
_EPOCH_MIN = 1e8                                  # 比這小的是計數器,不是日期
_ABS_TEXT = re.compile(r"^\s*(\d{9,14}(\.\d+)?|\d{4}\s*[-/.年]|\d{4}\s*[-/.]\s*\d)")
TS_TRUST = {"": 0, "platform_relative": 1, "platform_absolute": 2, "url_absolute": 3}
ABS_TS_SOURCES = ("platform_absolute", "url_absolute")   # 寫入端認得的兩種絕對來源


def _ts_from_text(text, now=None):
    """一張時間標籤 -> (epoch, 來源);解析不了回 (0.0, "")。

    絕對值(epoch、epoch 毫秒、ISO、「2024年11月5日」)算 platform_absolute;相對倒數
    (「3 小時前」)經 soc/core/util.py:parse_ts 錨在爬取當下(now)算 platform_relative。
    唯一允許的解析器就是 parse_ts,它自己那條法律也適用於此:不憑空造時間戳。
    """
    s = str(text or "").strip()
    if not s:
        return 0.0, ""
    ref = float(now) if now else time.time()
    if _EPOCH_MS_RE.match(s):
        s = f"{float(s) / 1000.0:.3f}"
    try:
        ts = float(parse_ts(s, now=ref) or 0)
    except (TypeError, ValueError):
        return 0.0, ""
    if not ts or ts < _EPOCH_MIN or ts > ref + 86400:
        return 0.0, ""                    # 計數器或未來的日期,不是這張貼文的時間
    return ts, ("platform_absolute" if _ABS_TEXT.match(s) else "platform_relative")


def _ts_from_url(url):
    """貼文網址上的 story_ts / utime / timestamp -> (epoch, "story_ts=…")。"""
    m = URL_TS_RE.search(str(url or ""))
    if not m:
        return 0.0, ""
    n = float(m.group(2))
    if n >= 1e11:
        n /= 1000.0                       # 同一個參數的毫秒寫法
    return (n, f"{m.group(1)}={m.group(2)}") if _EPOCH_MIN <= n <= time.time() + 86400 else (0.0, "")

# 留言區:帶 aria-label 的 article。回覆 = label 含「回覆/Reply」或巢狀在另一則留言裡。
# 只取元素「自己的」文字(不含巢狀回覆的文字)。
JS_COMMENTS = r"""(root, arg) => {
  const rx = new RegExp(arg.rx, "i"), rxr = new RegExp(arg.rxr, "i");
  const out = [];
  for (const art of root.querySelectorAll('[role="article"][aria-label]')) {
    const label = art.getAttribute("aria-label") || "";
    if (!rx.test(label)) continue;
    const up = art.parentElement ? art.parentElement.closest('[role="article"][aria-label]') : null;
    const nested = !!(up && rx.test(up.getAttribute("aria-label") || ""));
    let author = "";
    for (const a of art.querySelectorAll('a[role="link"]')) {
      const t = (a.innerText || "").trim();
      if (t) { author = t; break; }
    }
    const parts = [], w = document.createTreeWalker(art, NodeFilter.SHOW_TEXT);
    while (w.nextNode()) {
      const n = w.currentNode, t = (n.nodeValue || "").trim();
      if (t && n.parentElement && n.parentElement.closest('[role="article"]') === art) parts.push(t);
    }
    out.push({label, level: (rxr.test(label) || nested) ? 2 : 1, author, lines: parts});
  }
  return out;
}"""


class FacebookEngine(SiteEngine):
    name = "facebook"
    default_search_url = "https://www.facebook.com/search/top?q="
    login_url = "https://www.facebook.com/login"
    requires_login = True
    login_cookies = ("c_user", "xs")  # 登入成功後才會有
    group_label = "團體"
    ts_href = ""            # 時間戳連結的完整網址(permalink() 記錄,裡面的 time 參數是絕對時間)

    @staticmethod
    def blocked(page) -> bool:
        url = page.url.lower()
        if any(h in url for h in BLOCK_HINTS):
            return True
        try:
            body = page.inner_text("body", timeout=3000).lower()
        except Exception:
            return False
        return "log in to continue" in body or "登入即可繼續" in body

    def permalink(self, card):
        """時間戳連結平時 href 只有 ?__cft__…,滑鼠移上去才會換成真正的貼文網址。"""
        cands = card.locator('a[href^="?__cft__"]')
        for j in range(min(cands.count(), 4)):
            try:
                # 用 element handle:懸停後 href 屬性會被換掉,locator 就找不到原本的元素了
                a = cands.nth(j).element_handle(timeout=2000)
                a.evaluate("e => e.setAttribute('data-ts', '1')")  # 做記號:懸停後 href 變了,之後還要靠它找回時間戳連結
                a.hover(timeout=2000)
                self.pause(0.4, 1.0)
                h = a.evaluate("e => e.href")
            except Exception:
                continue
            m = POST_ID_RE.search(h)
            if m:
                self.ts_href = h      # 只多記一個字串:之後從中讀 story_ts/utime(絕對來源)
                return next(g for g in m.groups() if g), h.split("?")[0]
        return "", ""

    def extract(self, page, topic: str) -> int:
        """貼文卡片 = [role=feed] 底下帶 aria-posinset 的區塊;未捲到的卡片只是空的虛擬化占位。"""
        new = 0
        cards = page.locator('[role="feed"] [aria-posinset]')
        for i in range(cards.count()):
            card = cards.nth(i)
            try:
                if card.locator('[data-ad-rendering-role="profile_name"]').count() == 0:
                    continue  # 尚未渲染,或不是貼文
                raw_name = card.locator('[data-ad-rendering-role="profile_name"]').first.inner_text(timeout=2000)
                lines = [l.strip() for l in raw_name.splitlines() if l.strip() not in ("", "·", "追蹤", "加入", "Follow", "Join")]
                author = lines[0] if lines else ""
                msg = card.locator('[data-ad-rendering-role="story_message"]')
                text = msg.first.inner_text(timeout=2000).strip() if msg.count() else ""
                info = card.evaluate(JS_CARD)
            except Exception:
                continue
            if not text:  # 純圖片或分享貼文:退而取卡片文字
                try:
                    text = card.inner_text(timeout=2000).strip()[:500]
                except Exception:
                    continue
            if info["gid"] and info["user"]:  # 社團貼文:profile_name 是社團名,作者另取
                author = info["user"]
            self.ts_href = ""
            pid, url = ("", "") if self.a.no_hover else self.permalink(card)
            pid = pid or info["pcb"] or "h" + hashlib.sha1(f"{author}|{text[:200]}".encode()).hexdigest()[:12]
            if pid in self.posts:
                ex = self.posts[pid]
                if topic not in ex.topics:
                    ex.topics.append(topic)
                if self.a.max_depth >= 1 and ex.depth_done < self.a.max_depth:
                    self.enter(page, card, ex)  # 先前沒進成功,這次重新出現在搜尋頁時補進
                continue
            if self.expand_text(page, card):  # 先點「查看更多」,再重讀完整內文
                try:
                    m2 = card.locator('[data-ad-rendering-role="story_message"]')
                    text = (m2.first.inner_text(timeout=2000) if m2.count() else card.inner_text(timeout=2000)).strip()
                except Exception:
                    pass
            text = self.strip_more(text)
            if not url and info["gid"] and pid.isdigit():
                url = f"https://www.facebook.com/groups/{info['gid']}/posts/{pid}/"
            tags = list(dict.fromkeys(info["tags"] + HASHTAG_RE.findall(text)))
            post = Post(pid, url, text, author, info["gid"], info["gname"], [topic], tags)
            self.read_post_ts(post, info, hrefs=[self.ts_href])  # 讀貼文自己的時間戳(純 DOM 讀取)
            self.posts[pid] = post
            self.save(post)
            new += 1
            if self.a.max_depth >= 1:
                self.enter(page, card, post)
        return new

    def extract_groups(self, page, topic: str) -> int:
        new = 0
        for g in page.evaluate(JS_GROUPS):
            cur = self.groups.get(g["id"])
            if cur:
                if topic not in cur["topics"]:
                    cur["topics"].append(topic)
                continue
            self.groups[g["id"]] = {**g, "topics": [topic]}
            with self.groups_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(self.groups[g["id"]], ensure_ascii=False) + "\n")
            new += 1
        return new

    # ---------------------------------------------------------- 可靠點擊
    def click_until(self, loc, check=None, wait: float = 6.0, modes=("click", "force", "js", "key")):
        """依序用 4 種方式點擊,直到 check() 回傳真值(沒給 check 則第一種沒報錯的就算成功)。
        1 一般點擊(會先捲到可見處、等元素可點)  2 force 點擊(略過遮擋檢查)
        3 JS 的 element.click()(連被透明遮罩蓋住、座標點不到的按鈕也點得到)  4 聚焦後按 Enter
        成功回傳 check 的結果(或 True),全部失敗回傳 None。"""
        try:
            loc.scroll_into_view_if_needed(timeout=3000)
        except Exception:
            pass
        actions = {
            "click": lambda: loc.click(timeout=3000),
            "force": lambda: loc.click(timeout=3000, force=True),
            "js": lambda: loc.evaluate("e => e.click()"),
            "key": lambda: (loc.focus(), loc.page.keyboard.press("Enter")),
        }
        for mode in modes:
            try:
                actions[mode]()
            except Exception as e:
                self.log_debug(f"點擊方式 {mode} 失敗:{type(e).__name__}")
                continue
            self.log_debug(f"點擊方式 {mode} 已執行")
            if check is None:
                return True
            deadline = time.time() + wait
            while True:
                try:
                    res = check()
                except Exception:
                    res = None
                if res:
                    return res
                if time.time() > deadline:
                    break
                time.sleep(0.4)
        return None

    def find_dialog(self, page):
        d = page.locator(DIALOG_SEL)
        try:
            if d.count() and d.last.is_visible():
                return d.last
        except Exception:
            pass
        return None

    def comment_button(self, root):
        """找出可點擊的留言按鈕(role=button 那一層,不是裡面的空圖示 div)。"""
        for sel in COMMENT_BTN_SELECTORS:
            loc = root.locator(sel)
            try:
                if loc.count():
                    return loc.first
            except Exception:
                continue
        return None

    # ---------------------------------------------------------- 深度擷取(max_depth)
    def click_more(self, page, pattern, scope=None, fallback=None, pause=(2, 5)) -> bool:
        """點一次「查看更多…」類按鈕;點到回傳 True。先找 role=button,找不到再用文字比對(fallback)。"""
        root = scope or page
        finders = [root.get_by_role("button").filter(has_text=pattern)]
        if fallback is not None:
            finders.append(root.get_by_text(fallback))
        for finder in finders:
            try:
                n = finder.count()
            except Exception:
                continue
            for i in range(min(n, 5)):
                el = finder.nth(i)
                try:
                    if not el.is_visible():
                        continue
                except Exception:
                    continue
                # 點了要真的有反應(頁面文字長度改變)才算數,避免 force 點到遮罩上卻誤判成功
                try:
                    sig = lambda: page.evaluate("document.body.innerText.length")
                    before = sig()
                    ok = self.click_until(el, check=lambda: sig() != before, wait=2.0, modes=("click", "js"))
                except Exception:
                    ok = None
                if ok:
                    self.pause(*pause)
                    return True
        return False

    @staticmethod
    def strip_more(text: str) -> str:
        """去掉內文裡殘留的「查看更多」介面文字行。"""
        return "\n".join(l for l in text.splitlines() if not MORE_CONTENT_EXACT.match(l)).strip()

    def expand_text(self, page, card) -> bool:
        """在搜尋結果卡片內點「查看更多」展開內文。若點下去反而跳頁或開了視窗,就退回並回傳 False。"""
        before, had_dialog = page.url, self.find_dialog(page) is not None
        if not self.click_more(page, MORE_CONTENT, scope=card, fallback=MORE_CONTENT_EXACT, pause=(1, 2.5)):
            return False
        if page.url != before:
            page.go_back()
            self.pause(2, 4)
            return False
        if not had_dialog and self.find_dialog(page) is not None:
            page.keyboard.press("Escape")
            self.pause(1, 2)
            return False
        return True

    def read_comments(self, root, post: Post):
        """讀取目前頁面上已展開的留言,合併進 post.comments(依 id 去重)。"""
        have = {c["id"] for c in post.comments}
        last_top = ""
        for c in root.evaluate(JS_COMMENTS, {"rx": RX_COMMENT, "rxr": RX_REPLY}):
            lines = [l for l in c["lines"] if l != c["author"]]
            when = next((l for l in lines if TIME_LINE.match(l)), "")
            body = "\n".join(l for l in lines if not NOISE_LINE.match(l)).strip()
            if not body:
                continue
            level = c["level"]
            cid = hashlib.sha1(f"{post.id}|{level}|{c['author']}|{body[:100]}".encode()).hexdigest()[:10]
            if level == 1:
                last_top = cid
            if cid in have or level > self.a.max_depth - 1:
                continue
            have.add(cid)
            post.comments.append({
                "id": cid, "parent": last_top if level == 2 else "", "level": level,
                "author": c["author"], "time": when, "text": body,
                "hashtags": HASHTAG_RE.findall(body),
            })

    def read_post_ts(self, post: Post, info=None, hrefs=(), now=None) -> bool:
        """把貼文自己的時間戳寫進 post.meta;讀不到就不寫 meta["ts"]。

        信任順序(與 db_writer 的 ts_source 拼寫一致,它据此記欄位、不另猜):
          1 <time datetime>,或 data-timestamp/data-utime 上的絕對 epoch -> platform_absolute
          2 連結上已經寫著的 story_ts / utime / timestamp 參數           -> url_absolute
          3 卡片或貼文頁上的時間文字,絕對日期算 platform_absolute,相對倒數
            (「3 小時前」)經 parse_ts 錨在爬取當下 -> platform_relative
          4 全都解析不了:只留 time_label,不寫 ts。§1 的拒絕因此保持誠實 —
            絕不用爬取時鐘顶替一個不存在的時間戳。
        `info` 是呼叫端從已渲染元素讀回的 {dt, tl, tu}(JS_CARD / JS_VIEW_TS 的形狀),
        `hrefs` 是手上已有的連結(時間戳連結的完整網址)。兩者都是讀,不是請求。
        """
        info = info or {}
        now = float(now) if now else time.time()
        labels = []
        for x in [info.get("dt") or ""] + list(info.get("tl") or []):
            s = str(x).strip()
            if s and s not in labels:
                labels.append(s)
        urls = [str(h) for h in list(hrefs) + list(info.get("tu") or []) if h]
        if post.url and post.url not in urls:
            urls.append(post.url)
        dt = str(info.get("dt") or "").strip()
        if dt:                                            # 1: <time datetime> 是絕對的
            ts, kind = _ts_from_text(dt, now=now)
            if ts and kind == "platform_absolute":
                return self._set_ts(post, ts, "platform_absolute", dt)
        for h in urls:                                    # 2: 連結上已經寫著的時間參數
            ts, label = _ts_from_url(h)
            if ts:
                return self._set_ts(post, ts, "url_absolute", label)
        for s in labels:                                  # 3: 只剩文字標籤
            if s == dt:
                continue
            ts, kind = _ts_from_text(s, now=now)
            if ts:
                return self._set_ts(post, ts, kind, s)
        self._set_ts(post, 0.0, "", labels[0] if labels else "")   # 4: 只留標籤
        return False

    def _set_ts(self, post: Post, ts, source: str, label) -> bool:
        """寫 post.meta 的時間戳;同一貼文被重複進入時只升級、不降級。

        沒有 ts 時只記 time_label(讓拒絕記錄拿得到它讀不到的那段文字),絕不把
        爬取時間填進去。`ts_source` 是引擎對「這個數字怎麼來的」自己的說法,
        寫入端照抄,所以一個倒數標籤不會被當成絕對時間戳。
        """
        label = str(label or "")
        if label and not post.meta.get("time_label"):
            post.meta["time_label"] = label
        old = str(post.meta.get("ts_source") or "")
        if not ts or (post.meta.get("ts") and TS_TRUST.get(source, 0) < TS_TRUST.get(old, 0)):
            return False
        post.meta["ts"] = float(ts)
        post.meta["ts_source"] = source
        return True

    def read_view_ts(self, page, post: Post, root=None, now=None) -> bool:
        """在貼文頁/貼文彈窗裡補讀時間戳:卡片只有「3 小時前」,貼文頁有絕對的 datetime。

        只做一次 DOM 讀取(不多開頁面、不捲、不點);卡片已經讀到絕對值時連這次都省
        (讀取要省)。留言的 <time> 由 JS_VIEW_TS 排除,不會冒充貼文的時間。
        """
        if str(post.meta.get("ts_source") or "") in ABS_TS_SOURCES:
            return False
        root = root or page          # page.evaluate 讀整頁,不必另建 locator
        try:
            info = root.evaluate(JS_VIEW_TS, {"rx": RX_COMMENT})
        except Exception:
            info = {}
        try:
            here = str(page.url or "")
        except Exception:
            here = ""
        urls = [here] if POST_ID_RE.search(here) else []   # 只有真的是貼文網址才看它的參數
        return self.read_post_ts(post, info, hrefs=urls, now=now)

    def read_post_view(self, page, post: Post, root=None):
        """在貼文頁(root=整頁)或貼文彈窗(root=dialog)內讀取完整內文與留言。"""
        root = root or page.locator("body")
        self.read_view_ts(page, post, root)   # 時間戳:讀已渲染的元素,不改變任何動作
        msg = root.locator('[data-ad-rendering-role="story_message"]')
        if msg.count():
            self.click_more(page, MORE_CONTENT, scope=msg.first, fallback=MORE_CONTENT_EXACT)
            post.content = self.strip_more(msg.first.inner_text(timeout=3000))
        else:
            post.content = post.text
        if self.a.max_depth >= 2:
            post.comments = []
            if root.locator('[role="article"][aria-label]').count() == 0:
                btn = self.comment_button(root)  # 留言區沒展開時,點留言按鈕
                if btn is not None and self.click_until(btn):
                    self.pause(2, 4)
            for _ in range(self.a.max_scrolls):
                self.read_comments(root, post)
                if len(post.comments) >= self.a.max_comments:
                    break
                if self.click_more(page, MORE_COMMENTS, scope=root):
                    continue
                if self.a.max_depth >= 3 and self.click_more(page, MORE_REPLIES, scope=root):
                    continue
                break
            self.read_comments(root, post)
            post.comments = post.comments[: self.a.max_comments]
            if not post.comments:
                saved = self.dump_debug(page, f"post_{post.id}")
                print("  ! 沒讀到留言(可能沒有留言,或 aria-label 規則需調整)"
                      + (f",已存 {saved}.png/.html" if saved else ";params.yaml 設 debug: true 可存下截圖與 HTML"))

    def finish_view(self, page, post: Post, root=None) -> bool:
        if self.blocked(page):
            raise RuntimeError("遇到登入牆或安全檢查,已停止(不繞過)。")
        self.read_post_view(page, post, root)
        post.depth_done = self.a.max_depth
        self.save(post)
        print(f"    內文 {len(post.content)} 字 / 留言+回覆 {len(post.comments)} 則")
        return True

    def enrich(self, ctx, post: Post) -> bool:
        """已知貼文網址時,直接開新分頁進入。"""
        if post.depth_done >= self.a.max_depth or not post.url:
            return False
        print(f"  > 進入貼文 {post.id}  {post.url}")
        page = ctx.new_page()
        try:
            page.goto(post.url, wait_until="domcontentloaded")
            self.pause(4, 8)
            return self.finish_view(page, post)
        finally:
            page.close()

    @staticmethod
    def is_post_url(url: str, search_url: str) -> bool:
        if POST_ID_RE.search(url):
            return True
        base = lambda u: u.split("?")[0].rstrip("/")
        return "/search/" not in url and base(url) != base(search_url) and url != "about:blank"

    def enrich_from_card(self, page, card, post: Post) -> bool:
        """沒有貼文網址也能進入:在搜尋頁直接點擊該貼文卡片上的按鈕。
        方式 1:Ctrl+點時間戳連結 -> 新分頁開啟貼文(搜尋頁維持原位)。
        方式 2:點留言按鈕 -> 同分頁跳轉(處理完 go_back)或彈出貼文視窗(處理完按 Esc)。"""
        if self.a.max_depth < 1 or post.depth_done >= self.a.max_depth:
            return False
        ctx, search_url = page.context, page.url
        print(f"  > 點擊進入貼文 {post.id}")
        cands = card.locator('a[data-ts="1"], a[href^="?__cft__"]')
        for j in range(min(cands.count(), 4)):
            try:
                a = cands.nth(j).element_handle(timeout=2000)  # 同上:懸停後 href 會變,改用 handle
                a.scroll_into_view_if_needed(timeout=2000)
                a.hover(timeout=2000)
                self.pause(0.3, 0.8)  # 懸停時 Facebook 會把 href 換成真正的貼文網址
                with ctx.expect_page(timeout=6000) as pi:
                    a.click(modifiers=["ControlOrMeta"], timeout=3000)
                np = pi.value
                np.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:
                continue
            self.pause(3, 6)
            try:
                if self.is_post_url(np.url, search_url):
                    post.url = post.url or np.url.split("?")[0]
                    return self.finish_view(np, post)
            finally:
                np.close()
        btn = self.comment_button(card)
        if btn is None:
            print(f"  ! 貼文 {post.id} 找不到留言按鈕")
        else:
            before = page.url

            def opened():
                if page.url != before and self.is_post_url(page.url, search_url):
                    return ("url", None)
                d = self.find_dialog(page)
                return ("dialog", d) if d is not None else None

            try:
                res = self.click_until(btn, opened)  # 一般點擊 -> force -> JS click -> Enter,點到有反應為止
                if res:
                    self.pause(2, 4)
                    kind, dlg = res
                    if kind == "url":
                        post.url = post.url or page.url.split("?")[0]
                        ok = self.finish_view(page, post)
                        page.go_back()
                        self.pause(3, 6)
                        return ok
                    ok = self.finish_view(page, post, root=dlg)
                    page.keyboard.press("Escape")
                    self.pause(1, 2)
                    return ok
            except RuntimeError:
                raise
            except Exception as e:
                if self.debug:
                    traceback.print_exc()
                else:
                    print(f"  ! 點擊留言按鈕時出錯:{type(e).__name__}")
        print(f"  ! 無法進入貼文 {post.id}(時間戳與留言按鈕都沒有成功開啟)")
        return False

    def enter(self, page, card, post: Post):
        if self.enrich_from_card(page, card, post):
            self.pause(self.a.min_delay * 1.5, self.a.max_delay * 1.5)

    def enrich_pending(self, ctx, topic: str):
        if self.a.max_depth < 1:
            return
        pending = [p for p in self.posts.values() if topic in p.topics and p.depth_done < self.a.max_depth]
        no_url = sum(1 for p in pending if not p.url)
        if no_url:
            print(f"  ({no_url} 篇尚未進入且沒有網址,會在它們重新出現於搜尋頁時以點擊方式進入)")
        for p in [p for p in pending if p.url][: self.a.max_posts]:
            if self.enrich(ctx, p):
                self.pause(self.a.min_delay * 1.5, self.a.max_delay * 1.5)

    def crawl_query(self, page, topic: str, query: str):
        url = self.a.search_url + quote(query)
        print(f"[{topic}] 搜尋: {query}")
        resp = page.goto(url, wait_until="domcontentloaded")
        self.pause(4, 8)
        if page.locator('[role="feed"] [aria-posinset]').count() == 0 and not page.evaluate(JS_GROUPS):
            # 沒有任何貼文元素:印出診斷,debug 開啟時另存截圖與 HTML,方便判斷是 Not Found、登入牆還是選擇器失效
            saved = self.dump_debug(page, f"{slug(topic)}_{slug(query)}")
            body = page.inner_text("body")[:200].replace("\n", " ")
            print(f"  ! 找不到貼文元素 | HTTP {resp.status if resp else '?'} | 網址 {page.url} | "
                  f"標題 {page.title()!r} | 內文開頭 {body!r}")
            print(f"  ! 已存 {saved}.png/.html" if saved else "  ! params.yaml 設 debug: true 可存下截圖與 HTML")
        for i in range(self.a.max_scrolls):
            if self.blocked(page):
                raise RuntimeError("遇到登入牆或安全檢查,已停止(不繞過)。")
            got = self.extract(page, topic)
            gg = self.extract_groups(page, topic)
            total = sum(1 for p in self.posts.values() if topic in p.topics and self.keep(p))
            print(f"  scroll {i + 1}/{self.a.max_scrolls}  新增貼文 {got}  新增團體 {gg}  貼文累計 {total}")
            if total >= self.a.max_posts:
                break
            page.mouse.wheel(0, random.randint(500, 800))  # 步距小,卡片才會逐一渲染
            self.pause()

    def run(self, topics: dict):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            off = 40 * getattr(self.a, "window_index", 0)  # 多個視窗並排時錯開位置,避免完全疊在一起
            browser = pw.chromium.launch(headless=not self.a.headed,
                                         args=[f"--window-position={off},{off}"] if self.a.headed else [])
            ctx = browser.new_context(
                locale="zh-TW",
                storage_state=self.a.storage_state or None,  # 你自行登入後存的 session(選用)
            )
            page = ctx.new_page()
            try:
                for topic, queries in topics.items():
                    for q in queries:
                        self.crawl_query(page, topic, q)
                        self.enrich_pending(ctx, topic)  # max_depth >= 1 時才會動作
                        self.pause(self.a.min_delay * 2, self.a.max_delay * 2)  # 查詢之間再放慢
            except RuntimeError as e:
                print(f"!! {e}", file=sys.stderr)
            finally:
                browser.close()
