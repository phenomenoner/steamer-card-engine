# 離線研究資料介面

此介面只讀本地 JSON，不登入供應商、不存取網路、券商、活動帳本或策略執行。它提供研究輸入與點時可見性，不是回測、撮合或實盤資料接入。來源、時間和授權是**匯入者聲明**，格式檢查不證明其真實、資料覆蓋、可使用或可再散布。

## 執行

```powershell
.venv/Scripts/python.exe -m steamer_card_engine.research_data examples/research_data/finlab.json
.venv/Scripts/python.exe -m steamer_card_engine.research_data examples/research_data/finlab.json --as-of 2026-01-02T14:00:00+08:00
.venv/Scripts/python.exe -m pytest -q tests/test_research_data.py
```

不帶 `--as-of` 輸出完整正規化資料與 SHA-256；帶 `--as-of` 保留原資料指紋，僅輸出當時已發生且可見的紀錄。錯誤輸出 stderr、exit 2。Python 使用 `normalize(envelope)` 和 `visible_at(dataset, timestamp)`；先 normalize 再查詢，後者不對任意外部物件重新驗證。每次查詢回傳符合條件的所有紀錄，包含同一事件不同可見時間的修訂；使用者須明確選擇如何處理版本，不能假定它已取最後版本。

## 格式與時間

輸入包含 `schema: 1`、`metadata`、`adapter`、`data` 和 `timing`。三種例子是**自行創造的合成數字及自行定義的 JSON 封套**，不是下載結果、SDK 原生序列化或已取得授權的供應商資料。`metadata` 必須完整聲明 dataset ID、市場、IANA 時區名稱、盤別、日曆、幣別、價格與成交量單位、還原方式、缺值政策、固定商品範圍、下市處理、來源和授權；內容是文字聲明，程式不驗證交易日曆、時區資料庫、實際授權或可交易性。

每一來源日期或 Finnhub timestamp 必須對應 `timing` 的 `occurred_at` 和 `available_at`；時間均為含 UTC offset 的 ISO 格式。`available_at: null` 表示未知，該紀錄仍保存在資料集且參與指紋，但永遠不會由點時查詢返回。非 null 的可見時間不能早於事件時間。對日 K，匯入者須以能代表完整資料已發生的時間填入 occurred_at，並根據實際證據填 available_at；不可把交易日期、K 棒開始時間、目前下載時間或供應商宣稱更新時間自動當成歷史可見時間。Finnhub 的 source timestamp 是 K 棒位置，發生時間不得早於它。

數值僅限有限 JSON 數字或 null；null 保留，不補值。不同市場或供應商的零值語意不可猜測：例如 FinMind 記載無一般交易成交的某些日資料以 0 表示未公告價格；若作為缺值，匯入者需依來源證據在匯入前處理並記錄政策。價格調整、商品存續／下市、盤別與日曆均由聲明者判定，不能因通過格式檢查就用於實際撮合或消除存活者偏差。此切片只輸出 close，不提供 OHLC 順序、量價基準轉換或交易撮合。

## 正規化與指紋

每列含 symbol、field、value、occurred_at、available_at；時間正規化為 UTC，商品範圍與紀錄排序，拒絕相同商品、欄位、發生和可見時間的重複身分。指紋為不含 `fingerprint` 欄位的正規化 JSON，以 UTF-8、排序 object keys、無多餘空白、保留 Unicode，再做 SHA-256。數字原 JSON 型態屬內容的一部分，例如整數 100 和浮點數 100.0 不承諾相同指紋。指紋包括聲明與正規化 close，但不包含原始來源所有未使用欄位、原始檔雜湊或供應商帳號；若需完整來源稽核須另外保存原始檔與來源證據。

本機三份 fixture 的內容、聲明與時間相同，經三個獨立 adapter 得到相同指紋 `sha256:f9110e3b49d2cf6892d4fb5008b1e38134857993ce7aefaad41d8f730ece65be`；這是可由本機測試重新驗算的合成形狀證據，不是供應商資料正確性聲明。

## 可辨識的來源形狀與限制

- `finlab-close`：本機將日期為列、股票為欄的 `price:收盤價` 表匯出成 fixture 的 `rows` 物件。官方 [FinLab data 參考](https://studio.finlab.finance/docs/reference/data)描述日期列、股票欄與該欄位；其歷史 universe／可見時間及還原語意仍須逐表核對。
- `finmind-close`：接收 `date`、`stock_id`、`close` 行列表，是 [FinMind 股價日成交資訊](https://finmind.github.io/tutor/TaiwanMarket/Technical/) 的最小欄位子集；不從資料列推算可見時間或忽略零值特殊語意。
- `finnhub-close`：接收自行提供的 symbol、`s: ok` 和等長 `t`、`c` 陣列，是 [Finnhub Stock Candles](https://finnhub.io/docs/api) 的最小收盤價子集。文件稱日資料經拆股調整、盤中未還原；實際資料基準由匯入者明確聲明並核對，不從範例推論。

## 離線研究快照

用 `python -m steamer_card_engine.research_snapshot --plan <計畫.json> --data <本機資料.json> --as-of <含時區的時間>` 產生研究輸入快照。回覆包含原計畫、時間點、資料與快照指紋、可見收盤價及診斷。市場或盤別不符時不輸出觀察值，程式回傳 exit `4`。計畫與資料範圍相符但缺可見資料時回傳 exit `3`。輸出的收盤價可作研究，盤中回放另使用符合可見時間的成交事件。

FinLab、FinMind、Finnhub 的合成匯入已驗。商品、頻率、時區、歷史可見時間、資料版本、方案、保存及再散布條款依實際用途查證，帳號和授權由實際使用者另行確認。
