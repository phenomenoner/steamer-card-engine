# 第三代離線資料切片

`workshop_v3_data.synthetic_input()` 每次建立相同的合成行情、日曆與 manifest；不讀取外部資料。來源及日曆各有 ID 和 revision，manifest 的 `events_digest`、`calendar_digest` 使用專案 `card_program.digest` 對內容雜湊；`digest` 綁定其餘 manifest 欄位，包含上述兩個指紋。所有時間含偏移量，數值價格以字串表示。事件依可用時間排序，帶事件 ID、修訂、事件時間、可用時間、整股盤別及內容；來源修訂由 manifest 提供。

日曆只列出演練用的 2026-12-09 交易日和 2026-12-10 休市日，是合成案例，不是實際交易所日曆。`phase_at` 對未列日期及非 +08:00 時間拒絕判定，使用既有 `taiwan_market.session_phase`。`visible_events(data, at)` 依可用時間回傳所有已到達的版本，保留同事件的先前修訂；消費者決定是否採用最新修訂及時效政策。測試包含晚到、修訂、休市和相同輸入指紋。

合成資料供離線開發和紙上演練使用。[工坊資料來源](../../src/steamer_card_engine/workshop_sources.py)另支援指定格式的本機錄製檔。這些檔案須自行準備並確認使用與再散布權限，詳見[投影限制](demo-fixture-provenance.md)。
