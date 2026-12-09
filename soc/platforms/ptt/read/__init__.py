"""PTT read side.

Two providers, both read-only: `ptt` (PyPtt, live) and `ptt_file`
(offline rows in PTT's own shape). The session and the failure tables are
shared with the writer through `ptt.session`; row shaping lives in
`ptt.process`.
"""

PROVIDERS = {
    "ptt": "soc.platforms.ptt.read.live:PttReader",
    "ptt_file": "soc.platforms.ptt.read.file_import:PttFileReader",
}

__all__ = ["PROVIDERS"]
