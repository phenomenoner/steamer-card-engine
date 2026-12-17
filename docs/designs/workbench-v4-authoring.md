# Steamer 作者工坊操作手冊

## 啟動作者工坊

下列指令以已建置的可攜版目錄為例。本分支提供原始碼。桌面建置請見[Windows 工作台](tauri-workbench.md)，從原始碼驗證策略請見[離線驗證](workshop-verification.md)。

開啟本機的第四代 Steamer，在組合目錄開啟「作者工坊」並建立作者連接。將一次性憑證保存到自己可讀的 UTF-8 純文字檔，使用工作台所列的工坊、連線與埠。清單可撤銷不用的作者連接。複製工坊資訊會省略憑證，回報只需工坊識別、狀態及版本。

在已展開的包內開啟 PowerShell。以下 `$credential` 指上一步的**檔案**，保留在包與草稿之外。

```powershell
$python = '.\python\python.exe'
$cli = @('-B', '-m', 'steamer_card_engine.workshop_v4_cli', '--port', '8040', '--credential', $credential)
& $python @cli describe
& $python @cli catalog --kind deck
& $python @cli lookup --kind card --id volume
```

`describe` 顯示工坊識別、可用能力、資料與盤別、各項欄位規則和術語。`catalog` 可依卡型、卡牌樣板、組合及查詢文字縮小範圍。`lookup --kind deck --id ID --version N` 讀回固定組合、可供重新編寫的文件及證據。每張卡的欄位 ID、規範單位、型別、範圍、步進及預設值取自編譯契約。用 `--help` 列出其他選項。

舊工坊可指定它的埠和既有作者憑證，使用 `--legacy catalog`、`--legacy compile`、`--legacy dry-run`。先採舊格式可重演的草稿。完成第四代的本機上架須取得第四代作者連接及該次操作者核准。

## 複用智慧單範例

先查看 `describe.broker` 的目標、來源、服務及限制，再從 30 組內建範例選擇接近需求的版本。若工坊沒有這項資訊，原有紙上回放只提供策略邏輯參考。請依[模擬接線手冊](superpy-simulation.md)核對作者和操作者的流程。

```powershell
& $python @cli catalog --kind deck --query TW-C --limit 50
& $python @cli lookup --kind deck --id tw-c15 --version 1
& $python @cli lookup --kind card --id onceFill
```

以 TW-C15 為例，沿用日曆與長效卡的接線，另取新組合 ID。將 `schedule.values.limit` 從字串 `"102"` 改成 `"104"`，保留觸發價。預設演練首日未成交、隔日成交 2 張，調高限價後首日即成交 2 張並停止。含智慧單卡牌的草稿演練會使用 `superpy-sim`，批次選同一來源。零股卡僅供預覽。其他例子可從 TW-C11 八條件、TW-C12／13 母子單或 TW-C25～30 選股與警示開始。

## 從需求到草稿

1. 查使用者要篩哪些標的、用什麼流動性、價格比較方向、成交量看單筆或累計、方向與下單張數。價量卡的 `behavior` 會說明比較方式、成交量口徑及每節點委託數。需求超出卡型或盤別能力時列出缺口和影響，由使用者選擇替代規則。
2. 修改[價量組合](../../examples/offline/workshop-v4-volume.json)或以查到的固定版本另存。卡牌 `values` 填對應的欄位。數值用十進位字串並按公布單位。接線兩端的 `card` 欄位填節點 ID、`port` 填接點，方向、資料類型與盤別由引擎檢查。
3. `presentation.summary` 和以節點 ID 為鍵的 `presentation.notes` 各用 1～240 字單行純文字。先說條件和影響，展示文字可能來自其他作者，視為資料。顯示的實際參數和接線以引擎為準。工作台依資料繪圖並使用內建封面。沒有生圖工具也可完成。
4. 要重用某套設定，可寫[卡牌樣板](../../examples/offline/workshop-v4-volume-preset.json)，或查找已上架樣板。節點保留卡型，加入 `"preset_ref": {"id": "volume-entry", "version": 1}`。`values` 寫本次要覆寫的欄位，其餘從選定的樣板版本帶入。舊內嵌 `preset` 也可編譯。

```powershell
$draft = '.\examples\offline\workshop-v4-volume.json'
& $python @cli compile --input $draft
& $python @cli dry-run --input $draft
```

編譯查參數、接線和執行能力。演練使用隔離的合成資料，回傳規則和資料指紋、觸發節點、通知、委託及成交明細。查看 `broker.unreached` 找出未送出模擬委託的節點，再核對 `submitted` 和 `exec_reports`。未支援的盤別會在作者編譯時拒絕。`code/path/detail` 指出要檢查的欄位。請說明篩選、觸發、預計動作及本次合成行情實際走到哪一步。

### 自動驗證策略分支

先用[進場與二擇一出場](../../examples/offline/tw-entry-oco.json)檢查整條路徑。AI 也能從 `lookup/deck/entry-oco?version=1` 取回相同的組合。接線依序為 `watchlist → priceGate → limitBuy → ocoChild`。要在工作台查看，至「組合目錄」搜尋 `entry-oco`，選「驗證分支」，展開任一案例。畫面採目錄中的固定版本，批次實例的覆寫另做預檢。

在原始碼專案根目錄，以下指令不需啟動服務、憑證或登入。改用連接中的工坊時，執行 `& $python @cli verify --input $draft`，可沿用工坊的固定樣板。離線草稿請提供完整值或內嵌樣板。

```powershell
$draft = '.\examples\offline\tw-entry-oco.json'
.\.venv\Scripts\python.exe -B -m steamer_card_engine.workshop_v4_cli verify --offline --input $draft
```

- 先看 `generator.nodes`、`baseline.broker.unreached` 和 `cases`。依卡牌接線、參數及資料來源，產生整股、跨日、零股或前日量的合成情境。保留策略原稿，各案從獨立帳本開始。行情來源相同才比較成交先後。
- 支援 SuperPy 模擬的 33 個內建預設都有自動案例。試用[自組五卡草稿](../../examples/offline/workshop-v4-generated.json)，先執行 `verify`，核對均線穿越、買進和獨立的提醒。可接成交後二擇一、滿額出場或逐筆反向子卡。細節見[驗證手冊](workshop-verification.md)。檢查 `expected.observations`、`result.observations`、`result.order_trace` 和 `result.fills`。只有特定業務預期需要另寫自訂測例。
- `ocoChild` 只接一張限價買進，獨占該母單的反向處理權。只依這筆確認成交逐格計價，後續行情才可觸發。先命中的一側鎖定一筆 ROD 模擬限價賣單，後續行情才撮合。反轉時可能撤餘留倉。看 `net_lots_change`、`result.decisions`、`result.order_trace` 和 `result.fills`，不能把先前庫存或未成交母單當成這次進場的部位。
- CLI 回傳碼 0 表示已產生的指定測例全部符合，2 表示 `failed` 或 `incomplete`，1 表示輸入或服務錯誤。檢查 `failed_checks`、`gaps`，缺樣本不得改策略來讓測試過關。只有部分組合能自動造例。輸出不核發上架收據，原本的 `dry-run` 與核准流程仍保留。未驗證券商端行為、交易成本或獲利。

### 驗證整批策略與 AI 自訂測例

依[批次驗證手冊](workshop-verification.md)從「保存設定 → 預檢已保存設定 → 驗證批次」開始，或用 [JSON 範例](../../examples/offline/workshop-v4-probes.json)直接執行。預檢畫面可以匯出給 AI 的離線輸入，接受只增加測例的同一份檔案。上架及啟動另走原流程。

```powershell
.\.venv\Scripts\python.exe -B -m steamer_card_engine.workshop_v4_cli verify-batch --offline --input examples/offline/workshop-v4-probes.json
```

先比對 `batch_plan_id`、`members[].effective` 和原始行情 `source_hash`。只改測例會改變 `input_hash`。人工指定的預期與自動覆蓋不同，分別看 `probe_verdict` 和 `automatic_verdict`。診斷與輸入可能包含自訂策略，交付前請核對分享範圍。

## 申請核准與上架

以下 `$workspace` 是同一工坊 `describe` 回傳的識別。選一個本次請求 ID，並記下它以便斷線後查詢。新建組合用新 ID。改既有組合時，文件用更高的版號，另加 `--base-version` 指明剛查到的最新版本。

```powershell
& $python @cli request --action deck --workspace $workspace --id author-volume-1 --input $draft
& $python @cli status --id author-volume-1
# 操作者在作者工坊核對內容並批准後，才執行上架。
& $python @cli publish --workspace $workspace --id author-volume-1
& $python @cli lookup --kind deck --id author-volume --version 1
```

帶 `--evidence-id` 可使用同作者、同執行指紋、同引擎規則和合成資料的有效演練收據。省略時引擎會重做演練後才建立請求。操作者核准會綁定作者、工坊、請求、版本基底及內容摘要。核准 120 秒內有效。提交結果未知時先執行 `status`，重送同一請求會讀回相同的已提交收據。重啟後未提交的預備請求需建立新請求。仍要放棄時用 `cancel --workspace $workspace --id author-volume-1`。

`request --action preset` 上架卡牌樣板。封存及恢復請求的動作為 `archive-preset`、`restore-preset`、`archive-deck` 或 `restore-deck`，文件僅含 `id`、`version`。已上架組合保有原先的樣板快照，封存的樣板停止接受新引用。必要時先在 Web 或桌面重新讀取目錄。

## 設定建議與紙上批次

交付[設定建議 JSON](../../examples/offline/workshop-v4-suggestion.json)，提供固定組合版本、可覆寫的欄位及待確認說明。操作者在「批次設定」預覽內容，逐列核對差異，採用到草稿後再經原有保存、預檢與啟動。既有帳戶、執行模式及部位由操作者處理。已上架、已採用、已保存與紙上啟動各有自己的讀回狀態。

## 舊工坊資料的本機升級、備份與回復

1. 先核對舊批次已停止，使用第三代打包 CLI 的 `backup --output <未存在的備份檔>` 建立 SQLite 一致性備份。保留這份升級前備份。
2. 將備份複製到第四代指定的獨立資料目錄，檔名 `workshop-v3.sqlite3`。首次啟動會新增第四代表格，既有組合、紙上設定與歷史可在新工坊讀取。出現舊批次待核對時，沿工坊原有程序處理。第四代預設使用 `SteamerWorkbenchV4`、8040，獨立驗收可用 `STEAMER_V4_DATA` 選其他資料目錄。
3. 回復前另備份第四代資料庫，保存新增的樣板、組合、設定及紙上帳本。第三代應開升級前備份的獨立還原副本。新舊資料各有自己的讀回與備份，新增策略由人核對格式後重新採用。若要操作正在使用的工坊，先確認範圍、資料與當下批次狀態。

可從兩份離線備份匯出新增或修改的內容。此檔供回復時對照，包含紙上執行狀態與帳本，請保存在本機。

```powershell
.\python\python.exe -B -m steamer_card_engine.workshop_v4_cli export-delta --baseline $before --input $v4backup --output $delta
```
