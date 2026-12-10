"""Build the two things a user installs: the extension and the agent skill.

`pip` receives a wheel (or the sdist); the agent receives a folder with
SKILL.md and the reference documents. Both are produced from this one tree, so
the skill's copies are taken from docs/ at build time instead of being checked
in twice and drifting.

    python tools/package.py                  # -> dist/
    python tools/package.py --out D:/tmp/x

Deliberately outside the test suite: it writes artifacts. What must not drift
(the skill's frontmatter and the documents it ships) is checked by
`tests/test_skill_bundle.py` without building anything.
"""

import argparse
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The documents an agent needs after `pip install`: how to set a deployment up,
# what the CLI promises, how to verify it on a real machine, how to read a wall,
# and the briefing contract. The full repo has the rest (design, handover,
# deferred work).
REFERENCE_DOCS = ("docs/PROTOCOL.md", "docs/deploy.md", "docs/live-check.md",
                  "docs/checkpoint_decoder.md", "docs/BRIEFING.md",
                  "docs/KNOWLEDGE.md", "docs/RESEARCH.md")

INSTALL_MD = """# social-core skill

這是給 agent 的 skill：`SKILL.md` 是操作契約，`docs/` 是它引用的工具文件
（從專案原文複製，內容相同）。

## 安裝

1. 安裝命令列工具（extension）：

   ```bash
   pip install social_core-<version>-py3-none-any.whl
   # 需要瀏覽器（Facebook / Threads）時：
   pip install "social_core-<version>-py3-none-any.whl[facebook]"
   ```

2. 把整個 `social-core/` 資料夾放進你的 agent 的 skill 目錄
   （例如 Claude Code 的 `~/.claude/skills/`、OpenCode 的
   `~/.config/opencode/skills/`，或任何會自動載入 `SKILL.md` 的資料夾）。

3. 確認工具可用：

   ```bash
   soc doctor --json
   ```
"""


def build_skill(out):
    """Zip SKILL.md + the reference docs, under one `social-core/` folder.

    The folder is what an agent installs, so the archive keeps that shape
    instead of scattering files at the zip root.
    """
    zip_path = out / "social-core-skill.zip"
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / "social-core"
        docs = base / "docs"
        docs.mkdir(parents=True)
        shutil.copyfile(ROOT / "skill" / "SKILL.md", base / "SKILL.md")
        for rel in REFERENCE_DOCS:
            shutil.copyfile(ROOT / rel, docs / Path(rel).name)
        (base / "INSTALL.md").write_text(INSTALL_MD, encoding="utf-8")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(base.rglob("*")):
                if p.is_file():
                    z.write(p, p.relative_to(base.parent).as_posix())
    return zip_path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "dist"),
                    help="artifact directory (default: dist/)")
    a = ap.parse_args(argv)
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    os.chdir(ROOT)                    # the backend reads pyproject.toml here
    import setuptools.build_meta as backend

    wheel = backend.build_wheel(str(out))
    sdist = backend.build_sdist(str(out))
    skill = build_skill(out)
    for p in (out / wheel, out / sdist, skill):
        print(f"{p}  ({p.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
