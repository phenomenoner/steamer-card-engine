# 策略卡作者指南

卡片設計與實作範例

本指南說明人與 AI 如何撰寫、校驗、回放及貢獻卡牌。文中的提案語法與可執行範例有別。實作請從[作者快速入門](card-quickstart.md)開始，並參考 [CLI 規格](../CLI_SPEC.md)。

## 卡牌契約

| 概念 | 作者需提供 | 引擎需保存 |
| --- | --- | --- |
| CardSpec | 卡 ID、語言版本、卡版號、描述、適用市場、參數型別與單位、資料／特徵、條件、時段、狀態、Intent、範例。 | 原始檔 hash、規則語意 hash、編譯器與規則集版本、診斷。 |
| 卡實例 | 模板引用、標的與具體參數。方向、股／張／口、觸發價與委託價各自指定。 | 版本、已解析參數、商品／盤別、執行計畫 ID。 |
| DeckSpec | 卡實例、操作模式、股池、共享資金或部位限制、衝突處置。 | 啟用時的 Deck 快照、資源預算、能力 profile、操作者與啟用版本。 |
| Scenario | 合成行情／時間／回報、交易日、盤別、明確事件順序、初始部位、預期意圖／拒絕／成交狀態。 | 輸入及撮合模型版本、輸出摘要、逐筆差異、依賴與前後狀態。 |

最小規則集合包含型別化真假條件、比較和穿越、AND/OR、時間窗口、有限狀態、通知與一般委託意圖。進階規則用可編譯的原語加入二擇一、移動閾值、分批、依成交量啟動子卡、跨日保留和多商品條件。布林條件帶「真／假／資料未知」狀態。AND：有假則假，否則有未知則未知，其餘為真。OR：有真則真，否則有未知則未知，其餘為假。只有真的條件可觸發，且必要資料品質閘口仍須通過。未知值保留原因供畫面解釋。多分支同時命中採宣告的優先序。

## 作者先選卡型，再定義組合

CardSpec 明列類型與每個 port 的輸入輸出。選股卡輸出 `PoolSnapshot`，警示卡可輸出有期限的 `SignalEvent`，交易卡輸出受控 `Intent`。資料與指標作為共用 feature。特定卡型的 schema 只接受它有權產生的輸出。每個 Deck 可將同一個選股輸出接到多張卡，並以卡實例 ID 和輸入 port 指向來源。

- **卡牌編譯** 驗證卡型、運算、資料及單獨輸出。**Deck 編譯** 解析哪張卡的輸出接哪個 port，檢查缺少或多接、型別錯誤、市場與時序、循環，並計算共享訂閱與風控資源。
- Deck 保存輸入來源和卡版本的執行計畫，場景指定收到的股池版本。測試用一張選股卡同時產生警示及交易的股池，兩張下游卡的行為可各自驗證。加入錯接型別、已過期快照及盤中移除仍有持倉的負例。
- 特徵依資料可取得的時間、盤別、頻率及收 K 語意計算。盤後資料一律以它實際可用的時間進入盤中回放，避免把當日稍晚才公布的資料倒填進早先的選股。 [XQ 欄位與時間對位案例](https://www.xq.com.tw/learn/xspractice/xs-stockfield-support/)

## 寫卡步驟

1. 寫一句可檢查的規則，包含什麼條件、監控哪個標的、對哪個標的做什麼、適用時段及何時停止。選定進行中就成立或必須出現穿越事件，並明文說明首筆行情已達標時的待遇。
2. 列出所有參數的型別、單位、範圍及 UI 名稱。監控門檻與觸發後委託分開。價、量、百分比等在來源可精確時以十進位處理，明定市場跳動單位及正規化規則。
3. 宣告資料依賴與時計。每個欄位有市場、標的角色、盤別、資料粒度與最長資料年齡。指定是否要暖機、時間窗口以哪個交易日／盤段切分、資料失效時要等候什麼。
4. 描述誰持有跨事件狀態、到期或重啟要恢復哪些值。對有訂單的卡寫明部分成交、在途及結果未明如何處理。進階卡列明子狀態、最大狀態大小及有效轉移。
5. 完成一個正常和至少一個不應觸發或應被拒絕的場景。涉及互斥、回報、跨日等狀態時加對應例子。貢獻附 README 摘要、資料來源、MIT 相容授權和最低引擎版本。

### 可讀設定示意 · 二擇一出場

這是設計提案中的語法。模板、卡實例和輸入行情各自有身分，數值採合成資料。撮合可否成交由場景決定。

~~~toml
schema_version = "1"
id = "example.tw.exit-oco"
version = "0.1.0"
kind = "trade"
market = "TW"
session = "TW_REGULAR_BOARD_LOT"

[symbols.position_symbol]
type = "tw_equity"

[parameters.take_profit]
type = "decimal"
unit = "TWD_per_share"
default = "105.00"

[parameters.stop_loss]
type = "decimal"
unit = "TWD_per_share"
default = "97.00"

[parameters.exit_price]
type = "decimal"
unit = "TWD_per_share"
default = "97.00"

[parameters.lots]
type = "integer"
unit = "lot"
min = 1
default = 1

[constraints]
less_than = ["parameters.stop_loss", "parameters.take_profit"]

[inputs.last_trade]
symbol = "symbols.position_symbol"
field = "last_trade_price"
unit = "TWD_per_share"
value_max_age_ms = 2000
match_kind = "regular_trade"

[rules.take_profit]
operator = "gte"
left = "inputs.last_trade"
right = "parameters.take_profit"
emit = "intents.exit"

[rules.stop_loss]
operator = "lte"
left = "inputs.last_trade"
right = "parameters.stop_loss"
emit = "intents.exit"

[intents.exit]
symbol = "symbols.position_symbol"
side = "sell"
quantity = "parameters.lots"
price_type = "limit"
limit_price = "parameters.exit_price"
time_in_force = "ROD"

[lifecycle]
exclusive = ["rules.take_profit", "rules.stop_loss"]
initial_match = "eligible"
repeat_policy = "stop_on_trigger"
on_confirmed_rejection = "pause_and_explain"
~~~

示範 Deck 內卡實例以 `symbols.position_symbol=DEMO_A` 綁定一筆持倉，另一筆可改成 `DEMO_B` 並覆寫參數。100.00 → 105.00 → 96.00 應只有一筆賣出意圖，凍結在 105 觸發的卡版本。測試另外提供已知風控拒絕、結果待核對和部分成交等情境。介面可在實際卡型為兩邊設定不同的明確委託價格規則，本精簡示例讓兩個分支共用一個意圖。

## 編譯與驗收階梯

| 關卡 | 可判定的事 | 輸出 |
| --- | --- | --- |
| 靜態編譯 | TOML、欄位拼寫、枚舉、型別、單位、數值邊界、參考完整性、特徵環、狀態可達性、已支援原語和規則成本上限。 | 編譯產物或明確診斷。未知欄位和未知操作使編譯失敗。 |
| 目標能力檢查 | 市場、盤別、商品類型、特徵來源、資料粒度、下單方式、訂閱上限、布署模式。可用離線版本化 capability profile 或驗證用假券商。 | 支援、受限、待查或不支援，各有原因及待驗證項。 |
| 場景驗證 | 事件如何改變卡狀態，是否符合作者的命中、阻擋、重複、回報及中斷期望。帶著資料指紋和撮合設定重現。 | 每個場景的通過／失敗、實際事件和預期差異。 |
| 運行就緒 | 此刻帳戶、同步狀態、行情新鮮度、保留量、部署相容、授權模式與指紋。正式系統每次接收意圖時仍核對關鍵條件。 | Ready／受限／停用及可行的下一項動作。 |

採固定順序與格式序列化中介表示，例如十進位規格化、預設值展開、映射鍵排序。陣列在順序有行為意義時保留原順序。目標 profile 同樣使用內容指紋，同名換版時能辨識。產物列明語言、編譯器、核心原語／特徵版本、參數、相依圖與能力需求。草稿和外部匯入一律透過相同的編譯及驗證入口。來源指紋連結作者內容，語意指紋綁定已解析計畫，儲存時間等 metadata 置於證據檔。同一語意、同一版工具、同一目標得到一致產物。在執行計畫載入時，檢查 schema 和引擎相容、允許的原語以及原始版本指紋。機器報告標明語法已編譯、場景可重現、目標相容且當下就緒這幾個不同結論。變更卡、參數、規則集、目標 profile 或取用的資料合約，重新檢查相應能力及場景結果。

特徵也可編譯成有界、無環的依賴圖。例如 `1m bars → SMA(5) → cross_above`，編譯時可檢查 bar 粒度、價錢單位、暖機長度、當盤／跨盤需求及來源。暖機及即時資料檢查在 runtime 驗證。預先選定只看已收 K 或提供盤中更新，並聲明暖機的交易日範圍。預設跨資料缺口不推斷已穿越，先等到連續的有效值。相同來源及參數的特徵在同一市場及盤別共用，AI 看到的 feature ID 可追到實際來源。

## 讓 AI 與 CI 用同一套流程

**第一優先是 AI 能自行完成寫卡、編譯、讀錯誤、修正和再驗證。** 輕量編譯器提供確定性 CLI 和 Python 共用函式。UI 呼叫同一套服務。所有 CLI 指令都可在 stdin 已關閉、未登入、無網路、無桌面視窗的環境執行，具體設定由參數或本機檔案一次給足。

| CLI 契約草案 | 行為 |
| --- | --- |
| 呼叫契約 | 明確輸入及目標，缺欄位回傳錯誤。完全使用工作目錄內的規格與明確提供的目標檔。所有編譯及回放入口都可由無券商席位及模型服務的環境呼叫。雙引號及非 ASCII 路徑納入 Windows 驗收。 |
| stdout 與 stderr | `--json` stdout 僅一個 UTF-8 JSON 物件，成功或失敗均可解析，包含 `schema_version`、`phase`、`status`、`diagnostics`。stderr 提供選用診斷和日誌，機器模式無需辨識顏色、進度條或自然語言。 |
| 診斷與排序 | 錯誤碼穩定，含欄位路徑、行列、嚴重性、期待與實際值。能提供相關欄位或修正方向時一併列出。多個診斷依檔案、位置及錯誤碼穩定排序。 |
| 結束碼提案 | `0` `ok`，`2` `input_error`，`3` `invalid`，`4` `incompatible`／`limited`／`unverified`，`5` `scenario_failed`，`70` `internal_error`。每一步只回傳該階段結果。 |
| 產物 | 編譯與校驗以本機資料為輸入。指定輸出時，成功才以原子替換方式寫入。失敗 JSON 提供原輸入識別，讓 AI 可對同一工作檔修改重跑。 |
| 優先驗收 | 用只讀 CLI 輸出的 agent 從錯誤的單位修正卡牌，重新取得相同語意的產物。接著保留一條合格及一條會被風控擋下的場景，取得明確通過／失敗 JSON。 |

### 可執行離線範例

從專案根目錄執行，先將編譯產物存到可寫目錄。單卡支援 `--card`、`--bind NAME=SYMBOL` 與可重複的 `--param NAME=JSON_VALUE`。價格輸入是 JSON decimal 字串，張數是 JSON 整數。使用 `--deck` 時由 Deck 提供綁定及參數。既有 manifest 與 `replay run` 照原契約使用。

~~~sh
uv run --offline --locked steamer-card-engine author compile --deck examples/offline/tw-oco-deck.toml --out plan.json --json
uv run --offline --locked steamer-card-engine author check-target --plan plan.json --target examples/offline/tw-fixture-v1.json --json
uv run --offline --locked steamer-card-engine replay evaluate --plan plan.json --target examples/offline/tw-fixture-v1.json --scenario examples/offline/tw-oco-exit.json --json
~~~

編譯純本機，CLI 啟動保持輕量，離線模式的依賴邊界以匯入檢查及 JSON 回歸驗證。輸入在 `--card` 或 `--deck` 二選一。後兩步直接消費同一份 `plan_id`，引擎載入時查核該計畫內容和相容性。畫面的能力受限或證據不足回傳 `4` 與細分狀態供 AI 判斷。檢查碼供 CLI／UI／AI 共用，文字仍可本地化。成功、規格錯誤、能力缺口、場景失敗及內部錯誤以文件固定且不同的結束狀態表達。補資料或等候就緒與語法錯誤分別呈現。

~~~json
{
  "schema_version": "1",
  "phase": "compile",
  "status": "invalid",
  "compiler_version": "0.1.0",
  "diagnostics": [
    {
      "code": "UNIT_MISMATCH",
      "file": "exit-oco.toml",
      "severity": "error",
      "path": "card.intents.exit.quantity",
      "line": 57,
      "column": 1,
      "message": "Expected lot, got TWD_per_share"
    }
  ]
}
~~~

嘗試在卡牌副本把 `quantity = "parameters.lots"` 改成 `quantity = "parameters.stop_loss"`，再以 `--card` 編譯並綁定 `position_symbol=DEMO_A`，預期 `UNIT_MISMATCH`／exit `3`。修回 `parameters.lots` 再跑，exit `0` 後即可檢查能力與回放。現行單卡 v1 支援明確排序且互斥的 `gte`／`lte` 條件、ROD 限價、台股整股時段，以及張數與每股價格。輸入與意圖分層引用，卡內引用只向前置層。Deck 使用同樣 schema 編譯多卡，選股結果的連線須另行驗證。合成樣本的兩條條件共用固定限價 `103`，因此觸發仍可能在後續行情無法成交。

### 目標的資料與訂閱能力

目標檔可選擇加上 `capabilities`，供 `author check-target` 及 `replay evaluate` 靜態檢查：

```json
{
  "capabilities": {
    "data_fields": ["last_trade_price"],
    "worst_case_quote_age_ms": 2000,
    "max_unique_streams": 1
  }
}
```

一張二擇一卡可有兩條讀取相同商品的規則，訂閱預算只計一次。新增不同商品就需要額外名額。實際可接受的資料延遲取規則與目標中較短者。缺必要欄位、超過延遲限制或超出串流配額時，CLI 回傳各自診斷及 exit `4`。舊目標檔可維持原寫法。能力宣告用於離線驗收，實際券商資格、資料延遲與配額由實機驗證確認。

### Deck 接線預檢

```powershell
uv run --offline --locked python -m steamer_card_engine.deck_composition examples/offline/tw-deck-composition.json
```

範例以一張選股卡的有效股池接給警示卡與交易卡，回傳確定順序和兩個收件 port 所指向的快照 ID。預檢核對卡型能產生的輸出、來源和目的的型別、交易市場／盤別／頻率、重複或缺少的接線、股池可用時間及有向循環。有誤時回傳問題欄位或接線的機器診斷。這份接線目前供靜態預覽，卡牌行為由各卡執行流程驗證。

### 計畫版本登錄

`python -m steamer_card_engine.plan_registry` 管理本機既有編譯計畫。使用 `import --registry <資料夾> --file <計畫.json>` 匯入。相同內容會回傳同一個 `artifact_id`。異動以 `preview --base <舊 ID>` 預看計畫、來源指紋及卡片差異，再用相同 `--base` 和預覽回傳的 `--preview-id` 匯入。檔案以完整內容落盤，匯出不覆寫既有檔。

`verify --id <ID> --registry <資料夾> --target <目標.json>` 重驗目標能力。可附 `--scenario` 回放並讓機器可讀收據帶情境指紋、模擬結果與券商異動數。可用 `--out` 保留收據。

### 標準卡範例

本機瀏覽器的「標準卡」表單以 `examples/offline/tw-standard-cards.json` 作為合成正反例，顯示單一觸價、觸量、日價差、兩種移動出場與達標通知。門檻及冷卻時間依卡型可調整。通知卡回報合成通知事件，其他卡回報模擬交易訊號。CLI 可用 `python -m steamer_card_engine.standard_cards` 讀取同一檔案。訊號範例的委託動作為零。

AI 最少提交卡牌版本、參數差異、診斷、正反場景及適用條件。使用者可在 UI 檢視同一份差異與結果。成品能證明規則與指定場景的吻合程度，收益、交易權限及未涵蓋情境由各自證據判定。使用者透過操作面授權運行。避免讓回放輸入包含真實帳戶資料，範例以可分享的自造行情或經授權資料交付。

## 進階 CodeCard

待規則庫有實際表達缺口，再開放版本化擴充介面，例如 `on_event(snapshot, state) → state_patch, intents`。作者聲明輸入、狀態大小、可用動作、資源及確定性約束。引擎驗證 IPC 契約與每個輸出，保留版本、時間及逾時事件。Python 型別檢查和測試可支援行為審查，任意程式的隔離、資源及 I/O 權限另有執行時證據。初期以離線、模擬、明確允許的信任來源試行，正式模式另設驗收與權限。避免讓 CLI 或卡規格直接持有 API、帳號、檔案路徑或自由命令。
