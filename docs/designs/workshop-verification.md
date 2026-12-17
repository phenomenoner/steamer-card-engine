# 用同一份策略驗證 AI 的預期

想知道母單只成一張，子卡會不會提早賣出，可先跑[母子單與限時出場](../../examples/offline/workshop-v4-probes.json)。驗證只使用本機合成資料，無須啟動工作台、登入 SuperPy 或提供帳密。所有案例從獨立的模擬帳本開始，沒有實單入口。

## 在工作台重播

1. 雙擊 [Start-Steamer.cmd](../../Start-Steamer.cmd) 開啟 Tauri 工作台，或從已開啟的驗收中心切到「組合目錄」。搜尋 `tw-c12`、`tw-c13`、`tw-c21`，各按一次「加入實例」。只看單個預設版本時，可直接按「驗證分支」。例如搜尋 `tw-c15`，展開「首次觸發未成交，觀察後續排程」，可對照隔日是否重新委託。
2. 到「批次設定」，選 SuperPy 跨日智慧單合成來源及獨立紙上帳戶。前兩個實例按「調整參數」，把 `entry` 委託張數改為 4。第三個實例可切換出場優先順序。按「保存設定」及「預檢已保存設定」。
3. 在「啟動預檢」按「驗證批次」。這一步不會開始紙上執行。選實例、展開案例，查看行情、子卡啟動、逐筆成交、撤餘與留倉。預檢已過期、原批次有待承接部位或在途單時，請先核對原批次。要從空白帳本驗證可另存新設定。
4. 按「匯出離線輸入」。檔案含批次、參數、固定版本及必要的自訂組合，可能含私人策略，請自行決定分享範圍。AI 可對這個檔案執行下方指令，僅在最外層加入或修改 `probes`。回工作台按「匯入自訂測例」選擇修改後的輸入檔。匯入會比對本機預檢與完整原設定，檔案不能改動待驗證策略。直接拿另一份範例檔匯入不同的批次會被拒絕。
5. 「下載驗證結果」保留實際與預期值、驗證輸入和資料指紋。「只跑自動測例」可回到原批次。匯入只在本次驗證使用。若需再次匯入，請帶著 `probes` 重新匯出離線輸入，或取出結果的 `input` 欄位。

### 先看這三個差異

| 要問的問題 | 如何判讀 |
|---|---|
| 母單限買 4 張，只成 1 張 | `tw-c12` 等待全數成交，母單到期後仍留 1 張。`tw-c13` 在已成 1 張時就能處理該張。再檢查賣出量、成交時間與餘額。 |
| 13:20 同時停損及到期 | `tw-c21` 的 `exit.priority` 為 `1` 時選時間，為 `0` 時選價格。13:21 才觸發時，這份行情已沒有後續可撮合成交。較晚的出場時間會在 SuperPy 預檢時被拒絕。 |
| 兩個實例最後都買到 4 張 | 改選共用紙上帳戶，核對期初庫存分配和同時點成交量。在 09:02 只有 4 張的案例，先取得成交量的實例用完 4 張，另一個實例可能要等到 09:03、09:04 各買 2 張。展開「合跑差異」核對同一行情下的兩條紀錄。 |

共用帳戶的未分配庫存保留在帳戶層。實例沒有獲配時不能動用。只有在單獨跑符合預期且查到分配或同時點可成交量差異時，合跑偏差才會列入待核對。這保留了風險提示，無法證明所有偏差都由同一原因造成。錯誤標的、錯誤價格、唯讀訊號不符或帳本錯誤仍會失敗。

## AI 組好策略就能驗證

先拿一份[沒有手寫測例的五卡草稿](../../examples/offline/workshop-v4-generated.json)試跑。這份草稿沒有上架。成交量排名提供同一個股池給兩條分支，一條等五根收線後的均線穿越再限價買進，另一條遇到價量突破就提醒並記錄。更改節點 ID、排列順序或有效參數時，引擎從 `connections` 重建每一條輸入關係。

```powershell
$python = '.\.venv\Scripts\python.exe'
$cli = @('-B', '-m', 'steamer_card_engine.workshop_v4_cli')
$file = '.\examples\offline\workshop-v4-generated.json'
$json = & $python @cli verify --offline --input $file
$code = $LASTEXITCODE
$proof = $json | ConvertFrom-Json
$proof | Select-Object verdict,gaps
$proof.generator.nodes
$proof.cases | Select-Object id,failed_checks,closing_lots
$cross = $proof.cases | Where-Object id -eq 'ma_cross'
$cross.result.fills
$cross.result.observations.watch.alerts
"exit $code"
```

原稿應有五案。展開 `ma_cross`，09:06 收線上穿，09:07 才用後續成交買到 2 張。對照 `ma_gap`，缺一根收線時不買，獨立的價量提醒仍會發生。若要驗證二擇一，可把母單改成 1 張，將 `accumulate.order` 接到 `ocoChild.order`。引擎沿用進場前的行情，再從確認成交價安排停利、停損及反轉。這些檢查都不需要先寫 `probes`。

| 引擎讀取的內容 | 自動改變的合成輸入 | 實際核對 |
|---|---|---|
| 單筆價量、均線週期和比較方向 | 門檻兩側、少一根收線、相反方向、後續超出限價 | 首次觸發時間、標的、限價及成交 |
| 有效天數、總量、每日上限和時段 | 休市仍有行情、錯過首個時點、僅部分成交、首次限價落空 | 完整日期、各批張數、撤餘及重試 |
| 股池來源、產業、門檻和排序 | 前日量重新排名、同量、盤中更換成員 | 選出標的及變更時間 |
| 提醒來源、價量、部位及冷卻秒數 | 價量錯開、連續觸發、回落、失聯與待核對 | 每次通知的標的、原因及時間，紀錄卡是否收到上游結果 |
| 零股觸價與股數 | 整股達標但零股未達，或反過來 | 只讀零股、預覽股數、無整股委託 |

**判讀範圍**　目前有 33 組支援 SuperPy 本機模擬的內建預設，共 141 個自動案例。五檔放空組合 `depth` 使用另一種紙上回放，不在這個範圍。新組合可以沿用已支援的選股、條件、進出場、提醒與紀錄接線。實例覆寫會先套用，再產生預期。系統從合成資料與規則推算預期，與實際重播分開計算。用 `generator.nodes` 查看接線，用 `expected.observations` 及 `result.observations` 比對各節點，並核對 `limits`、`order_times` 和 `fills`。驗證只涵蓋產生的情境，無法替 AI 判斷策略是否符合原始投資意圖。

每組至多 10 個自動案例。遇到組合內有多個獨立下單節點、未支援接線、未觸及門檻或案例超額，查看 `gaps`。未完整時保留原參數，可將獨立寫單策略各自建成實例驗證共用帳戶，或針對具體期望加入自訂測例。自動行情可修改跨日、零股、前日量，並用成交量 0 模擬該時點無有效成交。這些由引擎產生的步驟不等同於下方自訂 `steps` 的輸入格式。回放請保留原稿或批次 `input` 和產生器版本，勿將引擎結果當成自訂預期。

## 給 AI 的批次離線指令

在原始碼專案根目錄的 PowerShell 執行。以下第一個檔案包含 22 個自動案例及 2 個事先定義的測例。保留 CLI 結束碼，避免將缺樣本當作通過。

```powershell
$python = '.\.venv\Scripts\python.exe'
$cli = @('-B', '-m', 'steamer_card_engine.workshop_v4_cli')
$file = '.\examples\offline\workshop-v4-probes.json'
$json = & $python @cli verify-batch --offline --input $file
$code = $LASTEXITCODE
$proof = $json | ConvertFrom-Json
$proof | Select-Object verdict,automatic_verdict,probe_verdict,case_count,batch_plan_id
$proof.probes | ForEach-Object { $_.checks | Where-Object { !$_.passed } }
$proof.members | Select-Object id,failed,differences,gaps
"exit $code"
```

| 可重跑輸入 | 重點 | 原稿的預期結果 |
|---|---|---|
| [自動分支](../../examples/offline/workshop-v4-verify-batch.json) | TW-C12、13、21，批次覆寫，原始行情與中途恢復比較 | 22 案，15 條自動路徑，無自訂測例 |
| [部分成交和時間競爭](../../examples/offline/workshop-v4-probes.json) | 母單只成 1 張，停損和到期同時發生 | 自動通過，2 個自訂情境共 16 項符合 |
| [跨日與分批](../../examples/offline/workshop-v4-probes-schedule.json) | TW-C14～19，首次觸發、首次成交、滿額、休市日、每日上限、時段和批次 | 29 個自動案例，2 個自訂情境共 28 項符合 |
| [警示、選股、零股及均線](../../examples/offline/workshop-v4-probes-alerts.json) | TW-C22～30，冷卻、換股、只預覽及無委託 | 33 個自動案例，2 個自訂情境共 51 項符合 |
| [基本條件單與泡泡出場](../../examples/offline/workshop-v4-probes-basic.json) | 獨立紙上帳戶，既有庫存部分賣出，另一策略自行買進 | 7 個自動案例，2 個自訂情境共 10 項符合 |

**反證練習**　另存第一份含測例的檔案，把 `partial-then-reverse` 中 `per-fill.fills` 第二筆預期賣價由 `"110"` 改成 `"109"`。維持行情及參數。預期總判定變為 `failed`，並列出該筆實際賣價。若只改了已匯出檔案的策略張數，指紋不一致時會要求重新預檢。

## 輸入與判定契約

- `schema` 必須是 `steamer-verify-batch/v1`。`profile` 沿用第三代批次設定，1～12 個實例，按 ID 固定次序。來源只接受 `superpy-basic` 或 `superpy-sim`。每個實例透過 `deck_id`、`deck_version` 和選填的 `overrides` 固定組合與參數。覆寫值按照節點 ID 分組。可在根層 `decks` 附自成一版的未上架組合，不能覆蓋既有版本。離線需要完整預設值或內嵌樣板。
- AI 新寫的輸入可先不填 `batch_plan_id`。輸出 `input` 已包含固定批次指紋。跨端重跑沿用這份文件。工坊匯入需要原指紋及完全相同的設定與草稿。`input_hash` 包含自訂測例，變更預期也會改變此雜湊。
- `probes` 選填，提供時須有 1～8 個不同 ID 的物件，各含 `id`、`expect`，可加 `steps`。省略步驟代表核對原始行情。每步要有 `at` 及十進位字串 `price`。選填 `symbol` 預設 DEMO-A，`volume` 是 1～10000 的整數張數。依時間排序，同時點可改不同標的。可用時點和價帶見 `market.board`。只替換首日原有的正式整股成交，保留其他商品與日期。每檔沿用上次指定價格，單筆成交量只改指定時點，重算該檔已提供的累計量。不可插入試撮、零股或不存在的行情。
- `expect` 以實例 ID 為鍵。每個實例至少一項。可核對委託筆數 `orders`、買賣成交張數 `buy_lots`／`sell_lots`、按標的的期末張數 `positions`、按節點的 `branch`、`triggered_at`、`activated_at`、通知次數 `alerts`。未選分支或未啟動可寫 `null`。整體通知節點 `notification_nodes` 忽略順序。`order_times`、`order_lots` 核對完整的委託次序。`fills` 逐筆核對 `at`、`symbol`、`side`、`lots`、`price`。無成交就寫空陣列。首日用 `HH:MM`，後續交易日保留 `YYYY-MM-DD HH:MM`。只接受資料欄位，不執行檔案內的程式或指令。
- 先讀 `verdict`。CLI 0 為本次整體符合，1 為輸入或服務錯誤，2 代表 `failed` 或 `incomplete`。`automatic_verdict` 表示基線、恢復與自動分支檢查。`probe_verdict` 只代表明列的自訂預期，未提供時是 `null`。任何失敗優先。自訂符合也不能消除未覆蓋的分支。核對 `probes[].checks` 的 `expected` 和 `actual`，再看 `members[].gaps`、`cases[].failed_checks` 及 `competition`。
- 原始行情會比對不中斷和中途序列化後恢復的完整狀態。每條路徑檢查委託參數、實例及帳戶歸屬、確認回報、成交序號、行情可用量、價格、時間、撤餘、資金和期末部位。自動分支相同的行情可共用一次批次重播，實例仍各自計算。原始行情和每個測例都保留資料指紋。
- 模擬帳本採用既有的零費用模型。泡泡出場卡的損益觸發邏輯沿用買賣兩側各 0.1% 的內部假設。這些結果無法估算真實交易成本或獲利。模擬匯出無法填補正式站 C07、D02，也不授予上架、登入或下單權限。

## 服務端與前端重驗

使用已連接的作者工坊時，從 [V4 手冊](workbench-v4-authoring.md) 取得 `describe` 和作者連接，使用 `verify-batch` 搭配原連接參數，省略 `--offline`。作者端 `POST /api/offline/workshop/v4/verify-batch` 收完整輸入。工作台端 `POST /api/offline/workshop/v3/verify-batch` 只收 `profile_id`、`revision`、`preview_id` 及選填的 `test_document` JSON 字串。工作台從已儲存設定重建計畫。兩端共用一次一批的隔離演練名額。實際提交仍需原有的 `dry-run` 收據與操作者核准。

建置好前端、備妥 Edge、Node、既有開發環境與 SDK 2.1.4 後，可指定一個新目錄跑隔離網頁測試。在專案根目錄使用 `& $python -B tools/verify_workshop_ui.py --output <新目錄>`。可用 `--case batch`、`smart`、`console` 或 `center` 縮小範圍。每個案例使用全新的本機資料與動態埠，停用券商登入。此測試不會開啟平日的工作台。
