"""網站引擎登記表。用延遲載入:只有被選到的網站才會 import。

合併後只有 Facebook 由 scraper 提供;PTT 由 social-core 既有的
`soc.platforms.ptt` pack 負責,不再從 pySocialMediaScrapper 帶進來。
"""
import importlib

SITES = {
    "facebook": ("facebook", "FacebookEngine"),
}


def get_engine(site: str):
    module, cls = SITES[site]
    return getattr(importlib.import_module("." + module, __package__), cls)
