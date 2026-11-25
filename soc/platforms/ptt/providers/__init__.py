"""PTT read providers (M1-b).

The read side is a per-purpose interface (`soc/core/readers.py`), so a PTT
deployment can bind `feed`/`comments` here and keep `replies`/`profile` on
whichever provider answers them. Nothing in the core knows these names exist.

    file_import.py  ptt_file — offline rows in PTT's own shape (the suite's
                    reader, and the one that proves the ingest mapping)
    live.py         ptt      — PyPtt, imported inside the call, never at
                    module import (it is an optional extra)

The mapping is the pack's business: PTT's own keys (`board`, `aid`, `date`,
`content`, `type`, `ip`) are unknown to `soc/core/providers/rowmap.py`, and the
container is the pack's grammar (`soc/platforms/ptt/container` rules), not
Facebook's prefixes. See `file_import.py` for what that means per row.
"""
