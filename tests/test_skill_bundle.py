"""What makes skill/SKILL.md installable, checked without building anything.

An agent finds a skill by its folder and reads the frontmatter first: a file
without `name` and `description` is just prose that happens to be lying there.
`tools/package.py` copies this file and a set of docs into the distributable
zip; the script is a build tool, but the shape it ships is a contract.
"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skill" / "SKILL.md"


def _frontmatter(text):
    assert text.startswith("---\n"), "a skill starts with its frontmatter"
    block = text.split("---", 2)[1]
    out = {}
    for line in block.splitlines():
        if ":" in line and not line.startswith((" ", "\t")):
            key, _, value = line.partition(":")
            out[key.strip()] = value.strip()
    return out


def test_the_skill_has_the_frontmatter_an_agent_reads_first():
    meta = _frontmatter(SKILL.read_text(encoding="utf-8"))
    assert meta.get("name") == "social-core"
    assert meta.get("description"), \
        "no description: nothing tells an agent when to load it"


def _package_tool():
    spec = importlib.util.spec_from_file_location(
        "social_core_package_tool", ROOT / "tools" / "package.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_every_document_the_skill_ships_exists():
    """The build copies these by path; a renamed doc must fail here, not at
    `python tools/package.py` on release day."""
    mod = _package_tool()
    missing = [rel for rel in mod.REFERENCE_DOCS if not (ROOT / rel).exists()]
    assert missing == [], missing
