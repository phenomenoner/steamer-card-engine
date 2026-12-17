# 台股離線交易時段與價量單位

## 商品及行情流

`steamer-card-engine author check-target` 和 `replay evaluate` 共用目標檔。合成商品可以沿用固定 `tick`。設定 `"tick_rule": "common_stock"` 時，商品須明列 `venue`（`TWSE` 或 `OTC`），目標時區須為 UTC+8，整股一張為 1,000 股。策略委託價格對目標的每個交易日檢查級距，閾值維持原本十進位價格語意。

普通股回放行情須帶股號、交易所、盤別、成交分類、發生時間及明確數量。 `quantity_units` 依盤別解讀為整股的張數或零股的股數，`quantity_shares` 一律為股數。二者擇一。沒有盤別與交易所欄位的舊版合成股數錄檔仍可用固定跳動 profile 重播。整股策略只使用相同股號、交易所及整股盤別的成交，錯盤、試撮、快照、過期、價格不符跳動及零量均不觸發。五檔中的零價有量、單邊、尾端零量及獨立更新時間要在接入五檔時保留語意。

## 日期與時段

交易日由測試資料明列。普通股策略只接受 09:00 至 13:25 前的整股連續撮合，以及既有目標限制內的成交與可見時間。時段分類也覆蓋盤前、收盤試撮、13:30 收盤撮合及零股時段。盤中零股在 2026-12-07 起從 08:30 受理，09:00 首次撮合。較早的測試日沿用 09:00 受理、09:10 首次撮合。延期開收盤、逐次集合競價、盤後盤別與零股送單由後續市場工作驗收。 [證交所交易制度](https://www.twse.com.tw/zh/products/system/trading.html) [證交所零股公告](https://twse-regulation.twse.com.tw/TW/int/DAT01.aspx?FLCODE=FE399225) [櫃買零股公告](https://dsp.tpex.org.tw/web/announcement/announcement_detail.php?content_file=MTE1MDA3MDQ2MzEuaHRtbA%3D%3D&content_number=MTE1MDA3MDQ2MzE%3D)

回放以普通股分級跳動檢查委託及成交價。上市千元以上股票的跳動在公告生效日 2027-07-05 從 5 元改成 1 元。 [證交所調整公告](https://www.twse.com.tw/staticFiles/news/news/tsecnews/8a8216d6a19afd9c01a1edd070c8053b.pdf) [櫃買交易規則](https://www.tpex.org.tw/en-us/mainboard/trading/rules/system.html)

## 驗收

`tests/test_taiwan_market.py` 由正常命令列編譯 Deck 及執行成交流。測試送入同股號零股、錯交易所、未知股號、試撮、錯跳動與零量，之後兩筆正確整股行情形成一筆成交 1,000 股、剩餘 1,000 股的紙上委託，券商異動為 0。時段測試也涵蓋休市日和規則生效日。

## 合成會話與訂閱配額

合成情境可透過 `session_fixture` 指定同一個假帳戶及訂閱上限。事件依可見時間表示登入結果、選帳、訂閱與斷線。引擎以交易所、盤別和股號識別訂閱。兩個消費者訂閱同一行情只占一個名額，另外一個盤別需獨立名額。選帳前、資料未訂閱、上一代留下的延遲行情均會回報原因，已收的合格行情回報資料延遲和連線世代。持久化回放的帳本名稱必須與合成帳戶對應。

`examples/offline/tw-stock-session.json` 包含登入逾時、憑證初始化模擬失敗、錯誤選帳、試撮、過期、零量與重接。在斷線時用 `--stop-after 16` 暫停後，第二個 CLI 程序使用同一個 `--journal` 與 `--account paper-tw` 接回，重建原訂閱及紙上委託。測試確認收到新世代行情才產生部分成交，保留原委託識別和剩餘 1,000 股。

```powershell
uv run --offline --locked steamer-card-engine author compile --deck examples/offline/tw-oco-deck.toml --out runs/stock-plan.json --json
uv run --offline --locked steamer-card-engine replay evaluate --plan runs/stock-plan.json --target examples/offline/tw-stock-target.json --scenario examples/offline/tw-stock-session.json --journal runs/stock-paper.sqlite --account paper-tw --stop-after 16 --json
uv run --offline --locked steamer-card-engine replay evaluate --plan runs/stock-plan.json --target examples/offline/tw-stock-target.json --scenario examples/offline/tw-stock-session.json --journal runs/stock-paper.sqlite --account paper-tw --json
```

### 零股資格判定

`python -m steamer_card_engine.odd_lot_replay` 可用 `examples/offline/tw-odd-lot.json` 離線判定上市普通股的盤中及盤後零股資格。輸入依股號、交易所和盤別隔離。委託以 1 至 999 股及符合跳動的價格檢查，保留市場試撮與盤別不符的原因。既有整股重播沿用原入口，範例的券商異動為零。
