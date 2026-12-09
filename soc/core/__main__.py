"""`python -m soc.core` — the same CLI, with no script name to speak.

The platform-scoped names have landed: installing this distribution (`pip
install -e .`) puts three console scripts on the PATH — `facebook`, `ptt` and `soc` —
and each one's name is a voice claim made before any file is read
(docs/PROTOCOL.md §3). This module is still how a deployment that has not
installed anything yet (a fresh VM, a copied folder) says `doctor`.

Running the module is the one spelling with **no voice of its own**, and that is
a decision rather than something left unwired: a module run is not a name typed
at a prompt, so there is no script accent to place between an operator's
`[output] dialect` line and the platform pack. With nothing in config.toml and
nothing exported, a module run answers in whatever accent the pack itself
declares — which is exactly the job a pack's `voice` field exists to do, and why
`python -m soc.core status --json` prints `output.chosen_by` naming the pack
rather than naming a script.

argparse's prog name follows the name on the keyboard — `ptt --help` and
`ptt awnser 7` say `ptt`, because an error line naming a different command than
the one somebody typed reads like they opened the wrong tool. This module passes
no name, so it keeps `facebook`: that is why the docs can write a daily round as
`facebook step` and mean either spelling. What differs between the spellings is the
accent and the number, never the verb list.
"""

import sys

from soc.core.cli import main

if __name__ == "__main__":
    sys.exit(main())
