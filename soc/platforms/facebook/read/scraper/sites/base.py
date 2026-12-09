"""網站引擎的共同基底。每個網站一個子類別,主程式依 site 參數挑選。

新增網站的步驟:
  1. 在 sites/ 新增 <site>.py,繼承 SiteEngine,設定類別屬性並實作 run()
  2. 在 sites/__init__.py 的 SITES 登記
  3. 引擎只要把資料整理成 core.models.Post(留言放在 post.comments),階層樹、#tag 與輸出由 core 負責
"""
import json
import os
import random
import sys
import time
from dataclasses import asdict
from pathlib import Path

from ..models import Post


class SiteEngine:
    name = ""                   # 對應 params.yaml 的 site 與 state/<name>.json
    implemented = True          # False = 只有骨架,主程式會略過並提示
    default_search_url = ""     # search-url 留空時使用,關鍵字會接在後面
    login_url = None            # 手動登入頁;None = 不需登入
    requires_login = False      # True:啟動前確認 state/<site>.json 可用,沒有或已失效就自動開視窗請你登入
    login_cookies = ()          # 登入成功後一定會出現的 cookie 名稱;用來偵測登入完成與驗證 state。空 = 改按 Enter 確認
    group_label = "容器"        # tree.md 中容器節點的稱呼(團體 / 看板 …)

    def __init__(self, args, out_dir: Path):
        """args 是 argparse.Namespace:search_url、storage_state、headed、no_hover、min_delay、max_delay、
        max_scrolls、max_posts、max_depth、max_comments、window_index。"""
        self.a = args
        self.out_dir = out_dir
        self.raw_path = out_dir / "raw.jsonl"
        self.groups_path = out_dir / "groups.jsonl"
        self.posts: dict[str, Post] = {}
        self.groups: dict[str, dict] = {}
        if self.groups_path.exists():
            for line in self.groups_path.read_text(encoding="utf-8").splitlines():
                d = json.loads(line)
                self.groups[d["id"]] = d
        if self.raw_path.exists():  # 斷點續跑
            for line in self.raw_path.read_text(encoding="utf-8").splitlines():
                d = json.loads(line)
                self.posts[d["id"]] = Post(**d)

    @property
    def debug(self) -> bool:
        return bool(getattr(self.a, "debug", False))

    def log_debug(self, msg: str):
        if self.debug:
            print(f"  [debug] {msg}")

    def dump_debug(self, page, name: str):
        """debug 開啟時,把目前頁面的截圖與 HTML 存到 <out>/<task>/debug/<name>.png/.html,回傳路徑前綴;否則不做事。"""
        if not self.debug:
            return None
        d = self.out_dir / "debug"
        d.mkdir(parents=True, exist_ok=True)
        base = d / name
        try:
            page.screenshot(path=str(base) + ".png", full_page=True)
            Path(str(base) + ".html").write_text(page.content(), encoding="utf-8")
        except Exception as e:
            print(f"  [debug] 存檔失敗:{type(e).__name__}")
            return None
        return base

    def pause(self, lo=None, hi=None):
        time.sleep(random.uniform(lo or self.a.min_delay, hi or self.a.max_delay))

    def add_group(self, gid: str, name: str, info: str, topic: str):
        """登記一個容器(團體/看板),寫進 groups.jsonl;即使底下沒有貼文,樹裡也會有這個節點。"""
        cur = self.groups.get(gid)
        if cur:
            if topic not in cur["topics"]:
                cur["topics"].append(topic)
                self._write_groups()
            return
        self.groups[gid] = {"id": gid, "name": name, "info": info, "topics": [topic]}
        with self.groups_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(self.groups[gid], ensure_ascii=False) + "\n")

    def _write_groups(self):
        with self.groups_path.open("w", encoding="utf-8") as f:
            for g in self.groups.values():
                f.write(json.dumps(g, ensure_ascii=False) + "\n")

    def keep(self, post: Post) -> bool:
        """clear-empty-url 開啟時,沒有 url 的貼文(第一層資料)不保留。留言沒有 url,不受影響。"""
        return not (getattr(self.a, "clear_empty_url", False) and not post.url)

    def kept_posts(self) -> list[Post]:
        return [p for p in self.posts.values() if self.keep(p)]

    def compact(self):
        """爬取結束後整理 raw.jsonl:每篇貼文只留最新一筆,並去掉被過濾的貼文。
        (raw.jsonl 平常是逐筆追加的紀錄,同一篇貼文會因為進入貼文而寫入多次。)"""
        tmp = self.raw_path.with_suffix(".jsonl.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            for p in self.kept_posts():
                f.write(json.dumps(asdict(p), ensure_ascii=False) + "\n")
        os.replace(tmp, self.raw_path)

    def save(self, post: Post):
        if not self.keep(post):
            return
        with self.raw_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(post), ensure_ascii=False) + "\n")

    def run(self, topics: dict):
        """topics: {topic: [query, ...]}。把結果寫進 self.posts / self.groups,並呼叫 self.save() 逐筆落地。"""
        raise NotImplementedError(f"{self.name} 引擎尚未實作")

    # ------------------------------------------------------------- session(登入狀態)
    @classmethod
    def validate_state(cls, path: Path) -> tuple[bool, str]:
        """檢查 state 檔:存在、是合法 JSON、含必要的登入 cookie 且未過期。回傳 (是否可用, 原因)。"""
        path = Path(path)
        if not path.exists():
            return False, "檔案不存在"
        try:
            cookies = json.loads(path.read_text(encoding="utf-8")).get("cookies", [])
        except (OSError, ValueError, AttributeError):
            return False, "檔案內容不是有效的 state JSON"
        if not cookies:
            return False, "裡面沒有任何 cookie(尚未登入)"
        now = time.time()
        by_name = {c.get("name"): c for c in cookies}
        for need in cls.login_cookies:
            c = by_name.get(need)
            if c is None:
                return False, f"缺少登入 cookie {need}"
            exp = c.get("expires", -1)
            if exp not in (-1, None) and exp < now + 60:
                return False, f"登入 cookie {need} 已過期"
        return True, "ok"

    @classmethod
    def save_session(cls, path: Path, timeout: int = 600):
        """開瀏覽器讓你自己登入(程式不處理帳密)。偵測到登入 cookie 後自動存檔並驗證;
        該網站沒有登入 cookie 可偵測時,改成登入後在終端機按 Enter。失敗會直接結束程式。"""
        path = Path(path)
        if not cls.login_url:
            print(f"{cls.name} 不需要登入,沒有 session 可存。")
            return
        from playwright.sync_api import sync_playwright
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=False)
                ctx = browser.new_context(locale="zh-TW")
                page = ctx.new_page()
                page.goto(cls.login_url)
                if cls.login_cookies:
                    print(f"[{cls.name}] 已開啟瀏覽器,請在視窗中自行登入(含雙重驗證),最多等 {timeout} 秒 …")
                    deadline = time.time() + timeout
                    while not {c["name"] for c in ctx.cookies()} >= set(cls.login_cookies):
                        if time.time() > deadline:
                            raise SystemExit(f"[{cls.name}] 等待登入逾時({timeout} 秒),已放棄。")
                        page.wait_for_timeout(1000)
                    page.wait_for_timeout(3000)  # 讓登入後的設定與 cookie 寫完整
                else:
                    input(f"[{cls.name}] 請在瀏覽器中自行登入,看到首頁後回到這裡按 Enter … ")
                ctx.storage_state(path=str(path))
                browser.close()
        except SystemExit:
            raise
        except Exception as e:  # 視窗被關掉、沒有顯示器、瀏覽器沒裝…
            raise SystemExit(f"[{cls.name}] 登入視窗無法完成:{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        ok, why = cls.validate_state(path)
        if not ok:
            raise SystemExit(f"[{cls.name}] 已存 {path},但驗證沒通過:{why}。請重新登入。")
        print(f"[{cls.name}] 登入完成,state 驗證通過 -> {path}(此檔等同登入憑證,請勿分享、勿上傳版控)")

    @classmethod
    def ensure_session(cls, path: Path):
        """state 可用就直接用;沒有或失效就自動開視窗登入,等登入並驗證完成才返回。"""
        ok, why = cls.validate_state(path)
        if ok:
            print(f"[{cls.name}] 使用既有 session:{path}")
            return
        print(f"[{cls.name}] {path} 不可用({why}),需要登入。")
        cls.save_session(path)
