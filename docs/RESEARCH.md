# 研究流程（research）

briefing 是「背景自動進來」；research 是「有事想知道，出去找」。它拆成三塊，
各有自己的擁有者：

| 東西 | 擁有者 | 位置 |
|---|---|---|
| 知識（找到的內容） | 每個部署自己 | `<state>/<platform>.db` 的 `knowledge` 表 |
| 研究排單（誰在搜尋） | 這台機器共用 | `~/.soc/research.db`（`$SOC_RESEARCH` 可覆蓋） |
| 搜尋端點（允許打哪裡） | 操作者宣告 | `config.toml` 的 `[research]` |

## 為什麼排單要共用

搜尋資源是機器等級的（同一個出口 IP、同一個帳號、同一個來源），不是資料夾
等級。兩個部署同時搜尋就是兩倍速率，所以排單放在部署之上：同一時間只有一張
單在跑，兩次搜尋之間至少間隔 `gap_s` 秒。**知識本身仍留在各自的部署**，不往
上搬。

## 流程

```bash
facebook research ask "某個社團的版規" --tag rule --topic groups/123
facebook research list              # 全機器的排單（管理視角）
facebook research run --max 3       # 認領自己的單、搜尋、寫進自己的知識庫
facebook research show <id>
facebook research cancel <id>
```

- `ask` 只寫排單，不搜尋。
- `run` 在一個 `BEGIN IMMEDIATE` 交易裡認領（檢查 gap 與是否有人正在跑），
  搜尋完把每個結果寫成知識列（`source` 是端點名、`query` 是原問題），
  最後把單子標成 done／failed。
- 端點依 `endpoints` 的順序嘗試，第一個有結果的勝出；失敗的端點會列在錯誤裡。

## 搜尋端點

`[[research.endpoint]]` 是操作者宣告的 URL 模板（必須含 `{q}`）：

```toml
[research]
endpoints = ["ddg"]

[[research.endpoint]]
name = "ddg"
kind = "html"
url = "https://html.duckduckgo.com/html/?q={q}"
```

- `kind = "html"`：讀答案裡的結果連結（目前認的是 DuckDuckGo 的 class）。
- `kind = "json"`：從 `items_path` 指到的列表讀 `title_path`／`url_path`／
  `summary_path`；需要 API key 時用 `token_env` 指定環境變數名。
- 沒有宣告任何端點時，預設用免費的 DuckDuckGo HTML 端點，所以新部署不必先有
  key 就能研究。

完整範例（含 Exa 風格的 JSON 端點）在 `config/config.toml`。

## 已知限制

- DuckDuckGo 是別人的網站：可能改版或擋人。那時錯誤會照實記在單子上，
  不會發明結果。
- `html` 解析目前只認 DuckDuckGo 的標記；別的 HTML 引擎需要自己的解析規則。
- 需要登入的來源仍然不做。
