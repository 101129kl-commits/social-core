# 打包與安裝：extension 與 skill

一個 repo 產出兩種東西，給兩種對象：

| 產物 | 給誰 | 內容 |
|---|---|---|
| `dist/*.whl`、`dist/*.tar.gz` | 執行工具的人 | Python 套件：`soc/core`、各平台 pack、`soc` / `facebook` / `ptt` 三個指令 |
| `dist/social-core-skill.zip` | 其他 agent | `SKILL.md` ＋ `docs/` 的參考文件 ＋ `INSTALL.md` |

## 建置

```bash
python tools/package.py            # 產物放 dist/
python tools/package.py --out D:/tmp/artifacts
```

腳本直接呼叫 `pyproject.toml` 宣告的 build backend（setuptools），不需要
額外安裝 `build`。skill 的參考文件是建置時從 `docs/` 複製的，只有一份原文。

## 安裝 extension

```bash
pip install social_core-<version>-py3-none-any.whl
pip install "social_core-<version>-py3-none-any.whl[facebook]"   # 需要瀏覽器時
```

`[ptt]`、`[threads]` 同理。裝好後 `soc` / `facebook` / `ptt` 會出現在 PATH
（Windows 是 `Scripts\`）。

## 安裝 skill

把 `social-core-skill.zip` 解開後的 `social-core/` 資料夾放進 agent 的
skill 目錄，例如：

- Claude Code：`~/.claude/skills/social-core/`
- OpenCode：`~/.config/opencode/skills/social-core/`
- 其他 agent：任何會自動載入 `SKILL.md` 的資料夾

裡面附 `INSTALL.md`，agent 自己讀得到。

## 驗證

```bash
soc doctor --json        # 工具本身
python -m pytest -q      # 打包前後都應全綠
```

wheel 內含 `soc/core/seed_data/`（notables 種子、敏感詞表、presets 副本，
與 repo 的 `data/` 由測試釘住逐位元相同）：沒有 repo 資料夾的安裝（只有
wheel）也找得到種子，`init` 與 `persona list` 在純 wheel 環境可直接運作
（2026-12-10 以「裝 wheel 到隔離目錄、從那裡跑 init」實測通過）。
交付前建議照此法冒煙一次，不要只在 repo 樹裡驗。

`tests/test_skill_bundle.py` 會在沒有建置的情況下檢查 skill 的
frontmatter 與它宣告要附的文件都存在；`tools/package.py` 本身不進測試，
因為它會寫檔案。
