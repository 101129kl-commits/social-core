"""Versioned default selectors for the browser provider.

The complexity this removes: fb-tools kept a hand-maintained
config/selectors.toml, and the operating manual was full of "the DOM
changed, someone re-probed, someone edited the file" war stories
(div[role='feed'] article matched nothing; div[id='comments'] no longer
exists on permalink pages; notification rows live OUTSIDE
div[role='main']). The values below are those measured, evidence-backed
conclusions — shipped with the code so a fresh install works and a
provider upgrade is `pip install`, not a re-probe ritual.

An operator who hits real drift overrides single keys in
config/selectors.toml (keys not listed here are reported by `facebook doctor`
as possible typos, which is how a silently-empty override becomes visible).
"""

DEFAULT_SELECTORS = {
    # --- write side ---------------------------------------------------------
    # post_comment_open is deliberately empty: on a permalink page the
    # composer already exists, and clicking the wrong "Comment" button
    # navigates away to the shared original post (measured 2026-11-05).
    "post_comment_open": "",
    "post_comment_composer": (
        "div[contenteditable='true'][aria-label*='Comment'], "
        "div[contenteditable='true'][aria-label*='留言'], "
        "div[contenteditable='true'][role='textbox']"),
    "post_comment_submit": "",
    "reply_link": ("div[role='button'][text*='Reply'], "
                   "div[role='button'][text*='回覆']"),
    "reply_composer": "",
    "reply_submit": "",
    "group_composer_open": (
        "div[role='button'][aria-label*='Write something'], "
        "div[role='button'][aria-label*='在社團中發表']"),
    "group_composer_textbox": "",
    "group_post_submit": "",
    # --- read side (roots are required; field overrides are optional) ------
    "fetch_feed_root": "div[role='article']",
    "fetch_comment_root": "div[role='article']",
    "fetch_profile_root": "#intro_side_bar_section_content",
    "fetch_notif_root": "div[role='listitem']:has(a[href])",
    "fetch_post_text": "", "fetch_post_author": "", "fetch_post_href": "",
    "fetch_post_time": "",
    "fetch_comment_text": "", "fetch_comment_author": "",
    "fetch_comment_href": "", "fetch_comment_time": "",
    "fetch_more_comments": "",
    "fetch_profile_name": "", "fetch_profile_bio": "",
    "fetch_notif_text": "", "fetch_notif_author": "", "fetch_notif_href": "",
}

# Empty value here = the capability silently stops working, so doctor says so.
REQUIRED_KEYS = {
    "post_comment_composer": "留言到貼文/社團貼文 (write.comment)",
    "reply_link": "回特定留言 (write.reply)",
    "fetch_feed_root": "巡逻內容器 feed (read.feed)",
    "fetch_comment_root": "讀某貼文留言 (read.comments)",
    "fetch_notif_root": "讀誰回我/提到我 (read.replies)",
    "fetch_profile_root": "查證個人頁 (read.profile)",
}
OPTIONAL_KEYS = {
    "group_composer_textbox": "社團發文 (write.post: 需要對話框內 textbox)",
    "group_post_submit": "社團發文送出按鈕 (空 = 按 Enter)",
    "post_comment_open": "開啟留言框的按鈕 (留空最穩)",
    "reply_composer": "回覆留言框 (空 = 沿用 post_comment_composer)",
    "reply_submit": "回覆送出按鈕 (空 = 按 Enter)",
}
OPTIONAL_FIELD_KEYS = ("fetch_post_text", "fetch_post_author",
                       "fetch_post_href", "fetch_post_time",
                       "fetch_comment_text", "fetch_comment_author",
                       "fetch_comment_href", "fetch_comment_time",
                       "fetch_more_comments", "fetch_profile_name",
                       "fetch_profile_bio", "fetch_notif_text",
                       "fetch_notif_author", "fetch_notif_href")
UI_LANGUAGES = "values cover zh-TW and en UIs (aria labels follow the account's language)"


def problems(selectors):
    """-> (problems, notes). An empty required value is a problem, because
    the action refuses to run rather than doing nothing silently."""
    out, notes = [], []
    for key, why in REQUIRED_KEYS.items():
        if not str(selectors.get(key) or "").strip():
            out.append(f"selector {key} is empty — {why} "
                       f"will refuse to run (facebook x-probe)")
    for key, why in OPTIONAL_KEYS.items():
        if not str(selectors.get(key) or "").strip():
            notes.append(f"{key} empty — {why}")
    return out, notes
