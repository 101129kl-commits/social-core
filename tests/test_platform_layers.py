"""The three-layer rule: a platform is not added until read, write and process exist.

The merge brought three real platforms into one tree, and each of them keeps
the same shape:

    soc/platforms/<id>/read/      fetch rows      (browser, api, file, PyPtt)
    soc/platforms/<id>/write/     send actions    (browser, api, PyPtt)
    soc/platforms/<id>/process/   shape rows      (canonical ts/container/tags)

Why a test instead of a paragraph in a doc: the Facebook split started as one
`providers/browser.py` that could both read and send, and the first time a
reader was asked to prove it could not click, the answer was "read the file".
A directory boundary is only real if something fails when it is crossed, so
this file fails when a real pack grows a layer and forgets another one.

Exemptions are declarations, not silence:

    Pack.skeleton = True    no reader/writer at all (mastodon, by design)
    Pack.fixture  = True    a scripted test platform (fake)

Everything else must have all three, each with a module that is not just
``__init__.py``, and read/write must publish a ``PROVIDERS`` table whose specs
point back into that pack.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = ROOT / "soc" / "platforms"
LAYERS = ("read", "write", "process")


def _pack_dirs():
    for path in sorted(PLATFORMS.iterdir()):
        if not path.is_dir() or path.name.startswith(("_", ".")):
            continue
        if not (path / "__init__.py").is_file():
            continue
        yield path


def _manifest(path):
    module = importlib.import_module(f"soc.platforms.{path.name}")
    return getattr(module, "Pack", None)


def _real_packs():
    out = []
    for path in _pack_dirs():
        pack = _manifest(path)
        if pack is None:
            continue
        if getattr(pack, "skeleton", False) or getattr(pack, "fixture", False):
            continue
        out.append((path, pack))
    return out


def test_the_three_real_platforms_are_all_present():
    """A guard against the test quietly passing on an empty set."""
    ids = {pack.id for _, pack in _real_packs()}
    assert {"facebook", "ptt", "threads"} <= ids, (
        "the merge's three real platforms must each be a layered pack; got "
        f"{sorted(ids)}")


@pytest.mark.parametrize("layer", LAYERS)
def test_every_real_pack_has_the_layer_with_a_real_module(layer):
    missing = []
    for path, pack in _real_packs():
        d = path / layer
        if not d.is_dir():
            missing.append(f"{pack.id}: no {layer}/ directory")
            continue
        modules = [p for p in d.glob("*.py") if p.name != "__init__.py"]
        if not modules:
            missing.append(f"{pack.id}: {layer}/ has only __init__.py")
    assert not missing, (
        "a platform is added with read, write and process together; these are "
        "incomplete:\n" + "\n".join(missing))


def test_read_and_write_publish_a_providers_table_that_points_at_themselves():
    bad = []
    for path, pack in _real_packs():
        for layer in ("read", "write"):
            init = path / layer / "__init__.py"
            if not init.is_file():
                continue
            text = init.read_text(encoding="utf-8")
            if "PROVIDERS" not in text:
                bad.append(f"{pack.id}.{layer}: no PROVIDERS table")
                continue
            module = importlib.import_module(f"soc.platforms.{pack.id}.{layer}")
            table = getattr(module, "PROVIDERS", None)
            if not isinstance(table, dict) or not table:
                bad.append(f"{pack.id}.{layer}: PROVIDERS is empty")
                continue
            for name, spec in table.items():
                if not isinstance(spec, str) or ":" not in spec:
                    bad.append(f"{pack.id}.{layer}.{name}: bad spec {spec!r}")
                elif not spec.startswith(f"soc.platforms.{pack.id}.{layer}."):
                    bad.append(
                        f"{pack.id}.{layer}.{name}: spec {spec!r} does not "
                        f"live in that layer")
    assert not bad, "\n".join(bad)


def test_process_is_not_a_bindable_provider():
    """Processing is data shaping; a `[read]` binding must never name it."""
    bad = []
    for path, pack in _real_packs():
        init = path / "process" / "__init__.py"
        if not init.is_file():
            continue
        module = importlib.import_module(f"soc.platforms.{pack.id}.process")
        table = getattr(module, "PROVIDERS", {})
        if table:
            bad.append(f"{pack.id}.process declares providers: {table}")
    assert not bad, "\n".join(bad)


def test_every_layered_pack_is_registered_in_pyproject():
    """A layer on disk that the install metadata never publishes is invisible."""
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    platforms = text.split('[project.entry-points."soc.platforms"]')[1]
    platforms = platforms.split("[project.entry-points.")[0]
    readers = text.split('[project.entry-points."soc.readers"]')[1]
    readers = readers.split("[project.entry-points.")[0]
    writers = text.split('[project.entry-points."soc.writers"]')[1]
    writers = writers.split("[project.entry-points.")[0]
    missing = []
    for path, pack in _real_packs():
        if f"{pack.id} =" not in platforms:
            missing.append(f"{pack.id}: no soc.platforms entry point")
        for layer, block in (("read", readers), ("write", writers)):
            if f"soc.platforms.{pack.id}.{layer}." not in block:
                missing.append(f"{pack.id}: no {layer} provider entry point")
    assert not missing, "\n".join(missing)


def test_a_new_platform_cannot_join_as_a_bare_manifest():
    """The failure this file exists for, rehearsed as a rule, not a habit.

    A pack can be a vocabulary alone (the registry allows it, and mastodon is
    exactly that). What it cannot do is *claim to be a live platform*: the
    three real ids must never carry an exemption flag, or the layer check above
    would silently skip them.
    """
    for pid in ("facebook", "ptt", "threads"):
        path = PLATFORMS / pid
        assert path.is_dir(), pid
        pack = _manifest(path)
        assert not getattr(pack, "skeleton", False), (
            f"{pid} cannot be a skeleton: it has read/write/process layers")
        assert not getattr(pack, "fixture", False), (
            f"{pid} cannot be a fixture: it talks to a real site")
