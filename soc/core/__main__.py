"""`python -m soc.core` — the same CLI, without installing a console script.

A deployment that has not run `pip install -e .` yet (a fresh VM, a copied
folder) still has to be able to say `doctor`. argparse's prog name stays `fb2`
either way, so the two spellings stay interchangeable in the docs until the
platform-scoped names land (M2).
"""

import sys

from soc.core.cli import main

if __name__ == "__main__":
    sys.exit(main())
