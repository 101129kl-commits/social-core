# 領域調查：社群發文與留言的「股票話題熱度」監測（2026-12-12）

> 支線 `feature/market-wind` 的調查輸出之一。用詞採中性表述；本檔只記錄
> 事實與方法，不构成投資建議。來源由子代理上網蒐集，日期 2026-12-12。

## 1. 近期案例（現象面）

- **美股 meme 股**：Roaring Kitty 僅靠社群貼文即可瞬間拉升注意力（盤前急漲），
  但無基本面支撐時續航極短（直播當日反而重挫）。→ 發文效應 = 注意力衝擊，
  首發強、重複遞減。
- **A 股題材**：生肖、名稱諧音、數字偏好等「沾邊命名」即可被當作題材，
  升溫快、回落也急；監管以多方聯動遏制非理性炒作。2026 年證監會查處
  「立帖為證」案：確定性漲幅承諾（低俗話術上熱榜→股價異常波動）被罰。
  → 「確定性話術 + 熱榜 + 股價異動重疊」已是可執法的構成要件。
- **台股**：PTT Stock 板盤中熱門標的經 Threads 轉貼擴散，形成
  「板面熱度→轉載→跟進」迴圈；網紅喊單爭議顯示「資訊分享」與
  「收費招攬」必須區分。

來源：
- https://www.bbc.com/news/articles/c6ppww72243o
- http://finance.people.com.cn/n1/2025/1120/c1004-40607940.html
- https://www.ptt.cc/bbs/Stock/index.html
- https://www.csrc.gov.cn/csrc/c100028/c7673660/content.shtml

## 2. 量化方法（學術依據，各一句）

| 方法 | 重點 |
|---|---|
| Cookson & Niessner（Reddit） | 按讚量與情緒可作散戶訂單流的代理變數 |
| SEC／AEA Finfluencers（Reply Guy） | 互動量常比內容品質更能預測價格影響 |
| Da–Engelberg–Gao | 個股搜尋量上升預測短期價格壓力 |
| Baker–Wurgler | 多項市場代理指標合成情緒指數 |
| Barber & Odean | 散戶只買「注意力所及」的股票 |

來源：
- https://arxiv.org/html/2104.01847v5
- https://academicweb.nd.edu/~zda/Google.pdf
- https://www.aeaweb.org/conference/2025/program/paper/i3ry3n4t

## 3. 中文股票辨識與升溫偵測（實作要點）

- **對照表**：TWSE／TPEx 上市櫃代號＋簡稱＋產業為底表（`twstock.codes`
  可同步），人工另維護俗稱/簡稱表並留版本。
- **降假訊號**：四碼代號須有符號邊界，排除年份/價格/數量語境；長詞優先；
  公司名與代號共現加權。「統一」「開發金」這類與日常詞重疊的名稱，
  須同文出現股價/買賣/代號語境才計入，否則僅列候選。
- **升溫判定**：每標的同板、同小時建 28–60 日 baseline；log1p 壓縮爆量；
  中位數/MAD 算 robust z-score；z>2–3 且討論量與參與人數**同步**升，
  才標記升溫。

來源：
- https://github.com/mlouielu/twstock
- https://www.twse.com.tw/zh/listed/listed/new-listing.html

## 4. 股價對照資料（免費來源）

- Yahoo Finance 台股 `.TW` 後綴（yfinance 日 K）、TWSE 公開資訊、`twstock`。
- 只做「話題桶 vs 收盤/成交量」的對齊觀察（同日與落後 1–3 日），
  **不作交易訊號**。

## 5. 合規界線（重點，非法律意見）

- 台灣證交法第 155 條：禁止連續買賣、散布訊息影響市場秩序等型態；
  未核准的收費招攬/推介可能觸投顧管理規定（金管會有裁罰與移送案例）。
- 中國證監會 2026「立帖為證」案：確定性話術上熱榜致股價異常波動，罰款；
  2025 年另有網路大 V 重罰禁入案例。
- **對本系統的含義**：系統只呈現熱度變化，不輸出買賣建議、
  不輸出確定性預測；persona 發文一律仍走 core 的閘門→節流→人工同意。

來源：
- https://law.moj.gov.tw/LawClass/LawSingle.aspx?pcode=G0400001&flno=155
- https://www.csrc.gov.cn/csrc/c100028/c7673660/content.shtml

## 6. 建議監測指標 vs 必須人工判斷

**可自動（核心做，保持無聊）**：
- 討論量（貼文＋留言）、互動量（讚/推/樓層深度）、不重複作者數與
  新作者占比、新題材/新別名首次出現、升溫 z 與降溫半衰期。
- 一律以 container（板/版）分組計算，不做全平台混算。

**必須人工（開工作單給 harness/使用者）**：
- 名稱歧義與假訊號確認、未核實傳聞、確定性漲幅話術判定、
  是否屬招攬推介、persona 發文是否可能影響話語熱度。
