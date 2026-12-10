# 知識層（knowledge）

`briefing` 是可丟棄的背景；`knowledge` 是有人決定「這個值得留」的筆記。
它住在每個部署自己的 `state/<platform>.db`，不會跨部署複製；之後的研究排單
（共用）把結果寫回**發單的那個部署**，資料仍然各自擁有。

## 一列是什麼

| 欄位 | 意思 |
|---|---|
| `topic` | 它是關於什麼（例如 `groups/123456`、`pricing`） |
| `tag` | 它屬於哪一類（分類，例如 `rule`、`person`、`market`） |
| `title` / `summary` | 一句話標題，以及可選的較長摘要 |
| `url` / `source` / `query` | 從哪裡來：頁面、來源名稱、當初的查詢 |
| `confidence` | 0–1，誰寫的誰負責；工具不自己發明 |
| `first_seen_at` / `last_seen_at` | 第一次與最後一次看到 |
| `superseded_by` | 被哪一列取代；被取代的列預設不顯示，但不是刪除 |

## 兩條讓它不會無限長大的規則

1. **非空 URL 是唯一的**：同一個頁面再看一次只更新 `last_seen_at`（若第一次沒有
   摘要，會補上），不會多一列。
2. **同 tag＋同正規化標題可被合併**：`compact` 把較舊的列指向最新的那一列
   （`superseded_by`）。舊歷史要不要刪，由 `compact --older-than-days N` 明說。

兩件事都只會在 `compact` 裡發生，不會偷偷發生在 `add` 或 `list`。

## 指令

```bash
facebook knowledge add --title "..." [--summary ...] [--url ...] \
    [--tag ...] [--topic ...] [--source ...] [--confidence 0.8]
facebook knowledge list [--tag ...] [--topic ...] [--all] [--max 100]
facebook knowledge show <id>
facebook knowledge tag <id> <tag>
facebook knowledge compact [--dry-run] [--older-than-days N]
facebook knowledge forget <id> | --tag T | --older-than-days N
```

`forget` 沒有選擇器時會拒絕：把整個知識庫清空是一個決定，不是預設值。

## 現在不做、但設計上留好的

- 研究流程（共用排單＋宣告的搜尋端點）會把找到的東西用 `source`／`query`
  寫進這裡（下一個切片）。
- 容器現在可以有 `topic`／`tags`（`scope classify`），而且**寫草稿的 prompt
  會讀它**；`knowledge` 的列本身還沒進 prompt，因為「這則貼文該看哪些筆記」
  需要比容器分類更細的關聯，不能靠把全部筆記塞進每個 prompt。
- 摘要的濃縮由外面的 agent 寫回（核心沒有模型），工具只負責合併、取代、過期。
