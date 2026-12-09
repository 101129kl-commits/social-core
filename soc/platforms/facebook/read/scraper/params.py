"""params.yaml 的讀取與檢查。留空的欄位使用預設值;不認得的欄位直接報錯。"""
import re
from pathlib import Path

from .sites import SITES

GLOBAL_DEFAULTS = {
    "site": "facebook",      # 預設網站;task 可自行指定 site 覆蓋
    "search-url": None,      # 留空 = 該網站引擎的預設搜尋網址(關鍵字會接在後面)
    "storage-state": None,   # 留空 = 用 <state-dir>/<site>.json;填檔名 = 所有 task 都改用該檔
    "headed": False,         # 顯示瀏覽器視窗
    "clear-empty-url": False,  # true:丟掉沒有 url 的貼文(第一層資料),不寫進 raw.jsonl,也不出現在 tree.md / tree.json
    "debug": False,          # true:存下除錯用的截圖與 HTML(<out>/<task>/debug/)、印出詳細錯誤與點擊細節
    "save-session": None,    # 網站名稱(如 facebook)或 true(task 用到的所有網站):手動登入存 session 後結束
    "no-hover": False,       # 不滑過時間戳取貼文網址
    "render-only": False,    # 不上網,只用既有 raw.jsonl 重新產生樹
    "min-delay": 6.0,
    "max-delay": 15.0,
    "state-dir": "state",    # session 存放資料夾,每個網站一個檔:state/facebook.json、state/threads.json …
    "out": "out",            # 輸出根目錄
    "parallel": True,        # task 同時各開一個視窗;false 則一個接一個
}
TASK_DEFAULTS = {
    "site": None,            # 留空 = 沿用 global.site
    "search-url": None,      # 留空 = 沿用 global.search-url,再沒有就用引擎預設
    "keywords": None,        # 必填,單一關鍵字(字串)
    "board": None,           # 看板名稱;site 是 ptt 時必填(例如 HatePolitics),其他網站忽略
    "max-scrolls": 20,
    "max-posts": 100,
    "max-depth": 0,          # 0=列表;1=進入貼文取內文;2=再取留言;3=再展開回覆
    "max-comments": 50,
}


def state_path(g: dict, site: str) -> Path:
    return Path(g["state-dir"]) / f"{site}.json"


def _coerce(name, value, default, where):
    """YAML 留空(None)用預設值;型別依預設值轉換,轉不過就報錯。"""
    if value is None:
        return default
    try:
        if isinstance(default, bool):
            if isinstance(value, bool):
                return value
            if str(value).lower() in ("true", "yes", "1"):
                return True
            if str(value).lower() in ("false", "no", "0"):
                return False
            raise ValueError
        if isinstance(default, int):
            if isinstance(value, bool):
                raise ValueError
            return int(value)
        if isinstance(default, float):
            return float(value)
        return str(value)
    except (TypeError, ValueError):
        raise SystemExit(f"params.yaml 錯誤:{where}{name} 的值 {value!r} 型別不對(應為 {type(default).__name__})")


def _merge(section: dict, defaults: dict, where: str) -> dict:
    if not isinstance(section, dict):
        raise SystemExit(f"params.yaml 錯誤:{where.rstrip(' 底下')} 的內容必須是「欄位: 值」的對應")
    unknown = set(section) - set(defaults)
    if unknown:
        raise SystemExit(f"params.yaml 錯誤:{where}有不認得的欄位 {sorted(unknown)};可用欄位:{sorted(defaults)}")
    out = {}
    for k, d in defaults.items():
        v = section.get(k)
        if d is None:  # 無預設值的字串欄位
            out[k] = None if v is None else str(v)
        else:
            out[k] = _coerce(k, v, d, where)
    return out


def _check_site(site: str, where: str):
    if site not in SITES:
        raise SystemExit(f"params.yaml 錯誤:{where}的 site {site!r} 不支援;可用:{sorted(SITES)}")


def load_params(path: Path) -> tuple[dict, dict]:
    import yaml
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise SystemExit("params.yaml 錯誤:最上層必須是 global / tasks 兩個區塊")
    extra = set(data) - {"global", "tasks"}
    if extra:
        raise SystemExit(f"params.yaml 錯誤:最上層只能有 global 與 tasks,多了 {sorted(extra)}")
    g = _merge(data.get("global") or {}, GLOBAL_DEFAULTS, "global 底下")
    _check_site(g["site"], "global")
    if g["min-delay"] > g["max-delay"]:
        raise SystemExit("params.yaml 錯誤:global.min-delay 不可大於 max-delay")

    ss = g["save-session"]  # 網站名稱 / true / false / 留空
    if ss is not None:
        if ss.lower() in ("true", "yes", "1"):
            g["save-session"] = "all"
        elif ss.lower() in ("false", "no", "0", ""):
            g["save-session"] = None
        else:
            _check_site(ss, "global.save-session")

    tasks_raw = data.get("tasks") or {}
    if not isinstance(tasks_raw, dict) or (not tasks_raw and not g["save-session"]):
        raise SystemExit("params.yaml 錯誤:tasks 底下至少要有一個 task(例如 task_1:)")
    tasks = {}
    for name, body in tasks_raw.items():
        where = f"tasks.{name} 底下"
        body = body or {}
        t = _merge(body, TASK_DEFAULTS, where)
        if isinstance(body.get("keywords"), (list, dict)):
            raise SystemExit(f"params.yaml 錯誤:{where}的 keywords 只能是單一個關鍵字(字串),不是清單")
        kw = (t["keywords"] or "").strip()
        if not kw:
            raise SystemExit(f"params.yaml 錯誤:{where}的 keywords 不可空白")
        if not 0 <= t["max-depth"] <= 3:
            raise SystemExit(f"params.yaml 錯誤:{where}的 max-depth 必須是 0~3")
        t["keywords"] = kw
        t["site"] = t["site"] or g["site"]
        _check_site(t["site"], f"tasks.{name}")
        t["search-url"] = t["search-url"] or g["search-url"]
        if t["site"] == "ptt":
            board = (t["board"] or "").strip().strip("/")
            if not board:
                raise SystemExit(f"params.yaml 錯誤:{where}site 是 ptt,必須指定 board(看板名稱,例如 HatePolitics)")
            if not re.fullmatch(r"[A-Za-z0-9_\-]+", board):
                raise SystemExit(f"params.yaml 錯誤:{where}的 board {board!r} 不是合法的看板名稱(只能有英數、底線、連字號)")
            t["board"] = board
        tasks[str(name)] = t

    sites_used = {t["site"] for t in tasks.values()}
    if g["search-url"] and len(sites_used) > 1:
        print("提醒:global.search-url 會套用到所有沒有自己 search-url 的 task;"
              "task 使用多個網站時,建議改在各 task 底下設定 search-url。")
    return g, tasks
