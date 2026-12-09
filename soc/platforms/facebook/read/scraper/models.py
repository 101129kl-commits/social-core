"""各網站共用的資料模型:topic > 容器(團體/看板/無) > 貼文 > 留言。"""
import hashlib
import re
from dataclasses import dataclass, field

HASHTAG_RE = re.compile(r"#(\w+)", re.UNICODE)
NO_GROUP = "(無容器)"  # 貼文沒有所屬團體/看板時的虛擬節點


@dataclass
class Post:
    id: str
    url: str
    text: str
    author: str = ""
    group_id: str = ""      # 容器 id:Facebook=團體、PTT=看板;沒有則留空
    group_name: str = ""
    topics: list = field(default_factory=list)
    hashtags: list = field(default_factory=list)
    content: str = ""        # depth>=1:進入貼文頁後的完整內文
    comments: list = field(default_factory=list)  # depth>=2:扁平留言清單,以 parent 串成階層
    depth_done: int = 0      # 已完成的深度,供斷點續跑
    meta: dict = field(default_factory=dict)  # 各網站自己的額外資訊(例如 PTT 的推數、發文時間)


def norm_hash(text: str) -> str:
    t = re.sub(r"\s+|https?://\S+", "", text.lower())
    return hashlib.sha1(t.encode("utf-8")).hexdigest()[:6]


def slug(s: str) -> str:
    return re.sub(r"[^\w]+", "_", s, flags=re.UNICODE).strip("_")
