# 行情觀察與重播

離線驗證請從[台股行情重播](taiwan-market-replay.md)開始。測試中的代碼與數值用於示範事件格式，沒有提供當日選股結果。

`tools/market_tape.py`、`tools/market_replay.py` 及 `tools/analyze_market_observation.py` 提供行情記錄處理與分析。`tools/market_observation_report.html` 是產生報告用的樣板。報告應區分收件時間、來源時間、成交及五檔快照。沒有新成交時，單靠時間間隔無法判定連線狀態。

公開行情和 SDK 行情的收集工具會使用外部服務。SDK 收集程式另依賴受版本檢查的外部錄製器 `swquote-recorder`，本分支未提供該元件或行情錄製檔。請先確認存取、使用及再散布權限。行情證據無法用來核實帳戶委託或成交。
