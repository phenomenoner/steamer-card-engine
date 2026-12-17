# 第三代工坊本機操作與復原

## 啟動與操作

1. 開啟候選資料夾內的 `steamer-workbench.exe`。桌面啟動或附著本機服務，並開啟第三代工坊。同一台電腦的瀏覽器可開啟 [第三代工坊](http://127.0.0.1:8000/#v3)，使用同一份目錄、設定和執行紀錄。
2. 從目錄加入組合。一個組合版本可加入多次，每個實例各有名稱與參數。保存設定、做預檢、核對資料來源、帳戶模式和持倉承接後啟動。重新開啟時可載入已保存設定和既有執行。
3. 用步進或播放推進離線資料。執行頁顯示各組的節點狀態、紙上資金、部位、委託和共用計算憑據。可以在設定關閉唯讀計算共用，以同一版本和資料比較結果。
4. 設定預設各組使用獨立帳戶。選擇共用紙上帳戶後，從帳本核對共同資金及逐組部位歸屬。撤單、改價與移轉先預覽，再確認預覽對應的最新修訂。
5. 停止後仍有保留時，核對原單並完成需要的紙上撤單。按「核對」結束待核對狀態。遇到過期畫面或連線中斷，用「讀取執行」確認最新狀態。

## Agent 與診斷入口

以下指令從候選資料夾執行。預設資料目錄為 `%LOCALAPPDATA%\SteamerWorkbenchV3`。桌面啟動時另設 `STEAMER_V3_DATA` 的使用者應提供同一路徑。兩種憑證各自留在該資料目錄。

```powershell
$workshop = Join-Path $env:LOCALAPPDATA 'SteamerWorkbenchV3'
.\python\python.exe -B -m steamer_card_engine.workshop_v3_cli --data-dir $workshop catalog
.\python\python.exe -B -m steamer_card_engine.workshop_v3_cli --data-dir $workshop compile --input .\flow.json
.\python\python.exe -B -m steamer_card_engine.workshop_v3_cli --data-dir $workshop dry-run --input .\flow.json
.\python\python.exe -B -m steamer_card_engine.workshop_v3_cli --data-dir $workshop propose --input .\flow.json
.\python\python.exe -B -m steamer_card_engine.workshop_v3_cli --data-dir $workshop --role operator runs
.\python\python.exe -B -m steamer_card_engine.workshop_v3_cli --data-dir $workshop --role operator diagnostics --id <run-id>
```

### 在 Web 和桌面顯示作者進度

在已經啟動的 Windows 本機包目錄執行。下列範例使用目前工作台資料夾 `$workshop`，以及作者準備好的組合檔 `flow.json`。

```powershell
$cli = @('-B', '-m', 'steamer_card_engine.workshop_v3_cli', '--data-dir', $workshop)
$work = & .\python\python.exe @cli work-begin --title '調整觸價進場條件' | ConvertFrom-Json
# Agent 現在撰寫內容。較長的工作可透過以下命令回報仍在製作。
& .\python\python.exe @cli work-pulse --id $work.id
& .\python\python.exe @cli compile --work-id $work.id --input .\flow.json
if ($LASTEXITCODE -ne 0) { throw '接線檢查失敗，請讀取工作結果' }
& .\python\python.exe @cli dry-run --work-id $work.id --input .\flow.json
if ($LASTEXITCODE -ne 0) { throw '隔離演練失敗，請讀取工作結果' }
& .\python\python.exe @cli propose --work-id $work.id --input .\flow.json
```

作者也可從 `activity` 讀取結果。草稿階段超過五分鐘未回報會顯示中斷。引擎重啟會保留近期紀錄並結束先前未完成的工作。未上架時可用 `work-close --id ID --outcome finished` 或 `cancelled`、`failed` 結束。既有 CLI 與 HTTP 客戶端直接呼叫編譯、演練、提案、封存或恢復時，引擎也會自動建立對應活動。個別 Agent 在本機編輯檔案期間需主動回報開工，工作台不監看其他程式或提示詞。瀏覽器與 Tauri 每兩秒讀取可見視窗的工作狀態，可收合小辦公室、查看工作歷程，或直接開啟實際上架的固定版本。內建卡牌實作的程式碼升級仍透過引擎更新。

輸入格式、可用接點與效果可由 `catalog` 及 `compile` 讀回。提交後，Web 與桌面會定期更新目錄；已保存設定和正在執行的批次仍固定原版本。遇到服務連線失敗，檢查資料目錄內的 `service.log` 及本機連接埠 8000。關閉桌面視窗之後，可用原執行識別在任一入口接回。

作者可用 `archive --input .\archive.json` 改變指定組合版本的可選狀態。輸入欄位為 `deck_id`、`deck_version` 和 `archived`，既有設定的固定引用可繼續讀取及預檢。解除封存後可加入新設定。

## 舊版匯入、備份與安全退出

1. 在前代 Web 及桌面來源各自開啟發明工坊，匯出已保存的組合歷史。也可在第三代匯入頁讀取同一視窗原本的資料。保留兩份匯出檔並標好來源。
2. 在新工坊選擇來源並載入 JSON，先預覽每筆。確認成功後從新目錄核對版本。舊執行歷史留在原有入口及資料庫。
3. 暫停、停止並核對紙上批次後，用本機 CLI 建立 SQLite 一致性備份，再送出服務結束指令。此指令只會結束自己的封裝服務，活動或待核對中的批次仍占用服務席位。自行從終端啟動的服務可由原終端結束。

```powershell
.\python\python.exe -B -m steamer_card_engine.workshop_v3_cli --data-dir $workshop backup --output .\workshop-v3-backup.sqlite3
.\python\python.exe -B -m steamer_card_engine.workshop_v3_cli --data-dir $workshop --role operator shutdown-service
```

4. 驗證回復時先使用新的資料目錄，把備份複製成 `workshop-v3.sqlite3`，再以 `STEAMER_V3_DATA` 指向該目錄開啟。讀回目錄、設定、執行識別、帳本及原單，並核對待處理的修訂。保留原資料目錄與前代候選，便於換回。

Windows 桌面程式需可用的 WebView2。這份手冊描述舊版封裝的操作方式，從目前原始碼啟動請參考[桌面工作台](tauri-workbench.md)。

## 在流程圖補充組合與卡牌說明

「組合目錄 → 查看接線與效果」會讀取所選版本的 `cards`、`connections`、卡牌接點型別與預設參數，在本機繪圖。箭頭標示傳遞的資料，多個下游會畫出分支。Agent 可在提交的新版本加入選用的 `presentation`。例如在泡泡出場的組合文件中加入以下欄位。

```json
"presentation": {
  "summary": "先確認策略持有的股票，再逐筆檢查是否該出場。",
  "notes": {
    "inventory": "這裡只檢查分配給本策略的部位。"
  }
}
```

`notes` 的鍵對應這個版本的卡牌實例 `cards[].id`。摘要與每則補充各為 1～240 字單行純文字。編譯會檢查說明所引用的節點。說明隨組合版本保存，執行計畫只取用實際卡牌、參數與接線。未提供補充的既有版本會顯示自動流程圖和卡牌效果。每張卡顯示組合預設參數，執行實例可在批次設定覆寫。
