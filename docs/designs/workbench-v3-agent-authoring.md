# Steamer 第三代工坊 · 卡牌與組合作者手冊

從這個入口可以查本機有哪些卡牌、重用既有策略、填寫組合、試編譯、隔離演練，並把已授權的版本上架給工作台。程式、資料與執行分屬三個位置。Agent 透過作者 CLI 編寫工作台內容，Steamer 引擎依固定版本執行，Web 與桌面從引擎讀取同一份目錄。

新版操作請參考[作者工坊手冊](workbench-v4-authoring.md)。

## 操作選單

| 想做的事 | 目前入口 |
| --- | --- |
| 查底層卡牌、參數、接點、已上架組合 | `catalog`。先篩 `cards` 和 `decks[].deck`，保留版本、狀態和來源證據。 |
| 重用既有組合，這次換兩個數值 | 在「批次設定」選固定組合版本，調整該實例的參數。 |
| 修改組合預設、調整接線或分支 | 複用目錄的 `.deck` 文件，改 `cards`、`connections`、參數和說明。沿用組合 `id` 時用未占用的 `version`，另一條獨立策略用新的 `id`。 |
| 用既有卡牌規則做參數配置 | 填組合節點的 `values`。需要有名字與版本的預設時，可在節點內附 `preset` 快照。 |
| 試編譯／隔離演練 | `compile`／`dry-run`，兩者都接收同一份組合 JSON。會留下活動紀錄。 |
| 上架到操作者的組合目錄 | `propose` 會重跑隔離演練，成功後寫入該工作區的 SQLite。再以 `catalog` 確認 `id@version` 與內容。 |
| 卡牌行為超出引擎已有能力 | 說明缺少的輸入、規則或效果，交由引擎開發。V3 作者目錄提供內建卡牌和版本化組合。獨立預設庫是舊工坊的功能，V3 組合用內嵌預設。 |

## 連到正確的工坊

對已啟動的封裝工作台，在**對應的封裝目錄**執行下列命令。先從啟動設定確認實際資料目錄和連接埠。一般桌面預設如同下列範例。若桌面設有 `STEAMER_V3_DATA`，或使用獨立測試引擎，傳該引擎的值。CLI 會自行讀作者憑證，聊天回報只需要目錄及操作結果。

```powershell
$python = '.\python\python.exe'
$data = Join-Path $env:LOCALAPPDATA 'SteamerWorkbenchV3'
$port = 8000
$cli = @('-B', '-m', 'steamer_card_engine.workshop_v3_cli', '--data-dir', $data, '--port', $port)
$raw = & $python @cli catalog
if ($LASTEXITCODE -ne 0) { throw ($raw -join "`n") }
$catalog = $raw | ConvertFrom-Json
$catalog.cards | Select-Object id, title, effect
$catalog.decks | Select-Object @{n='id';e={$_.deck.id}}, @{n='version';e={$_.deck.version}}, status
$catalog.cards | Where-Object id -eq 'volume' | ConvertTo-Json -Depth 12
```

原始碼開發環境的 Python 路徑為 `.\.venv\Scripts\python.exe`。已有可用服務時直接連。出現 `LOCAL_SERVICE_UNAVAILABLE` 時，先確認選到的資料目錄、連接埠和服務是否對應。兩個 workspace 的組合目錄由各自的引擎管理。

## 把想法翻譯成組合

「從流動性前兩檔裡找股價達 102 元、當筆至少 3 張的事件，符合時紙上買 1 張並記錄結果。」先讀 `conditions` 組合是否接近，再查 `liquidity`、`volume`、`journal`。`liquidity.pool` 的輸出接 `volume.pool` 的輸入，`volume.receipt` 接 `journal.upstream`。流動性篩選還有最低股價，示例明列沿用 50 元。

把[示例 JSON](../../examples/offline/workshop-v3-authoring-example.json)複製到草稿位置，再用實際需求調整。這份例子也示範在組合內附上有名稱的卡牌預設和白話說明。

| 欄位 | 填法與工作台用途 |
| --- | --- |
| `schema`, `id`, `version` | 此輸入使用 `steamer-workshop-deck/v2`。`id` 是穩定識別，`version` 是正整數，目錄以兩者鎖定版本。 |
| `name` | 1～42 字的策略名稱，顯示在組合目錄與詳情。寫策略用途，門檻放參數或摘要。 |
| `scope.market`, `scope.session` | 台股整股離線演練使用 `TW` / `TW_REGULAR_BOARD_LOT`。盤中零股現有部分卡牌可編譯，執行能力欄位為 `false`。 |
| `cards[].id`, `.card` | `id` 是組合內唯一的節點名稱。`.card` 引用 `catalog.cards[].id`。卡型和展示名稱可從目錄讀回。 |
| `cards[].values` | 把該卡 `fields` 的每個 `key` 都填上。數值用 JSON 字串，對照目錄的 `label`、預設 `value`、`min`、`max`、`step` 和單位。無欄位的卡用 `{}`。 |
| `cards[].preset` | 選填。以 `steamer-workshop-card/v1` 提供 `id`、`version`、`title`、`base`、`values`。`base` 要對應節點的 `.card`。節點 `values` 決定實際執行參數。採用預設時，把預設值填入節點；有客製差異時告知使用者。 |
| `connections[]` | 每筆有 `from` 和 `to`，各填 `card`（**節點 `id`**）及 `port`（接點名）。來源的輸出型別須符合目標輸入型別。每個必要輸入一個來源，且無循環。 |
| `presentation.summary`, `.notes` | 0.3.3 起選填。說明策略條件與效果。`notes` 以節點 `id` 為鍵，每段 1～240 字單行純文字，隨版本保存。流程圖、接線、欄位和效果由工作台根據組合生成。 |

### UI 與圖片

組合詳情會呈現標題、版本、節點、接線、組合預設及作者補充。批次設定承接操作者的資料來源、紙上帳戶和實例參數。0.3.3 的封面由前端選用隨包素材，新組合會使用內建策略封面。作者可以省略美術，照常交付接線圖、摘要和節點補充。可掛自訂封面後，可採用橫向的行情曲線風格或抽象量價圖，避免把條件數值畫在圖裡。現行組合格式只收上表欄位。

## 試編譯、演練、讀回

`$draft` 是已寫好的 UTF-8 JSON 絕對路徑。若預期要在打開的工作台顯示作者進度，應在起草前執行 `work-begin`，並沿用同一識別。工作較長時，使用 `work-pulse --id $work.id` 讓兩次進度回報的間隔少於五分鐘。

```powershell
$raw = & $python @cli work-begin --title '價量雙條件草稿'
if ($LASTEXITCODE -ne 0) { throw ($raw -join "`n") }
$work = $raw | ConvertFrom-Json
$raw = & $python @cli compile --work-id $work.id --input $draft
if ($LASTEXITCODE -ne 0) { throw ($raw -join "`n") }
$compiled = $raw | ConvertFrom-Json
$raw = & $python @cli dry-run --work-id $work.id --input $draft
if ($LASTEXITCODE -ne 0) { throw ($raw -join "`n") }
$exercise = $raw | ConvertFrom-Json
```

- `compile` 回傳 `flow_id`、執行能力、解析後的順序和接線。`dry-run` 回傳 `validated`、資料指紋、日期、處理幀數、節點狀態和效果種類。結果適用於內建合成資料。使用者需要某張卡確實觸發時，應核對演練的實際結果與相關資料情境。
- 失敗時讀 `diagnostic.code`／`path` 及 `detail`。例如 `TYPE_MISMATCH` 先查兩端各自傳什麼資料，`INVALID_PARAMETER` 依目錄核對上下限、單位及增量。帶工作識別的失敗會結束該次活動。修正草稿後再開新的活動，若回應中斷則先讀 `activity` 和 `catalog` 核對結果。
- 草稿交付只需 `work-close --id $work.id --outcome finished`。已授權上架時，在同一個開啟中的工作改用 `propose --work-id $work.id --input $draft`，並讀回 `catalog`。版本衝突時先把已存在的內容與草稿比對，再決定是否要提交下一版。

## 使用者回報與術語

回報按「從哪裡挑標的 → 什麼時候觸發 → 會做什麼 → 有哪些限制 → 已驗到哪一步」來寫。列出使用者指定的設定與沿用的預設，最後附草稿、演練或上架的狀態。若某張卡只通過接線檢查，照實說明。

例如使用者只說「到 3 張就買」，先釐清「3 張指單筆成交量，還是今天累計成交量？」兩種條件的卡牌能力不同。釐清後可回報「已設為單筆至少 3 張，且股價達 102 元。沿用最低股價 50 元、最多選兩檔，符合時紙上買 1 張。已用內建資料走過三個節點，草稿等你確認。」若已上架，則附上實際讀回的名稱與版本。

| 技術字詞 | 對使用者的說法 |
| --- | --- |
| card type / node / preset | 卡牌種類／這個組合裡的某張卡／一套已命名的卡牌參數 |
| deck / deck version / instance | 策略組合／固定版本／本次使用的一份組合，可個別調參 |
| port / connection / `PoolSnapshot` | 傳入或送出資料的位置／把上一張的結果交給下一張／候選標的清單 |
| `AccountPositionView` / `StrategyPositionView` | 帳戶持倉清單／歸這個策略管理的持倉 |
| `SignalEvent` / `Intent` / `PaperOrderRef` | 交易條件達標／預定的紙上委託動作／已建立的紙上委託紀錄 |
| `StageReceipt` / `Notification` | 卡牌執行結果／本機通知 |
| compile / dry-run / publish | 檢查參數和接線／用內建資料隔離演練／放入本機組合目錄 |

交付前逐項確認工作區、組合版本、適用盤別、預設值與單位、所有必要接點、說明所引用的節點、演練資料與結果、上架授權和目錄讀回。需要備份、換版或恢復時，使用[工坊操作手冊](workbench-v3-operations.md)。
