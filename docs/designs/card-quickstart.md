# 策略卡作者離線快速入門

這個例子從既有的二擇一出場卡出發，將標的綁定到合成商品 `DEMO_A`，編譯、檢查目標能力，再以合成行情回放。先依 [安裝指南](../SETUP.md) 建立專案 `.venv`，再從儲存庫根目錄用 PowerShell 執行。範例以本機合成資料運行，所有輸出寫入一個新的工作目錄。

## 建立工作副本並執行

```powershell
$scratch = Join-Path (Get-Location) ('runs\card-quickstart-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $scratch | Out-Null
$card = Join-Path $scratch 'card.toml'
Copy-Item examples\offline\tw-oco.toml $card
.\.venv\Scripts\python.exe -m steamer_card_engine author compile --card $card --bind position_symbol=DEMO_A --out "$scratch\plan.json" --json
.\.venv\Scripts\python.exe -m steamer_card_engine author check-target --plan "$scratch\plan.json" --target examples\offline\tw-fixture-v1.json --json
.\.venv\Scripts\python.exe -m steamer_card_engine replay evaluate --plan "$scratch\plan.json" --target examples\offline\tw-fixture-v1.json --scenario examples\offline\tw-oco-exit.json --json
```

三步的 `$LASTEXITCODE` 均應為 `0`，JSON 的 `status` 均為 `ok`。回放應顯示 `mode: offline_paper`、`origin: synthetic`、`broker_mutations: 0`，並產生一筆意圖、紙上委託和部分成交。

## 練習診斷和修正

以下只修改剛才的工作副本：把張數錯誤地指向每股價格，再編譯。不要沿用先前的 `plan.json` 判斷失敗的編譯；負例使用獨立輸出路徑。

```powershell
$source = [IO.File]::ReadAllText($card)
[IO.File]::WriteAllText($card, $source.Replace('quantity = "parameters.lots"', 'quantity = "parameters.stop_loss"'))
.\.venv\Scripts\python.exe -m steamer_card_engine author compile --card $card --bind position_symbol=DEMO_A --out "$scratch\bad-plan.json" --json
$LASTEXITCODE
```

預期結束碼 `3`、`status: invalid`，診斷 `UNIT_MISMATCH` 指向 `card.intents.exit.quantity`，內容為 `Expected lot, got TWD_per_share`。將參照改回張數並重新編譯：

```powershell
[IO.File]::WriteAllText($card, $source)
.\.venv\Scripts\python.exe -m steamer_card_engine author compile --card $card --bind position_symbol=DEMO_A --out "$scratch\fixed-plan.json" --json
$LASTEXITCODE
```

預期 `0` 和 `status: ok`。如需驗證修正後計畫，以 `fixed-plan.json` 取代上方檢查與回放命令中的 `plan.json`，重新執行兩步。

## 繼續撰寫與委派

- 從維護中的 [單卡範本](../../examples/offline/tw-oco.toml)、[Deck 範本](../../examples/offline/tw-oco-deck.toml)、[目標](../../examples/offline/tw-fixture-v1.json)及[場景](../../examples/offline/tw-oco-exit.json)出發；工作草稿與輸出放在自己的可寫目錄。要貢獻可分享的範例時，卡、Deck 和合成場景可依現有命名放進 `examples/offline/`，以相對連結引用，避免提交帳戶資料和憑證。
- 查閱 [作者指南](card-authoring.md) 的可執行離線範例及支援範圍、[Card 規格](../CARD_SPEC.md) 和 [CLI 規格](../CLI_SPEC.md)。作者指南也包含尚未實作的設計，請區分其提案與可執行範例。
- 可交給 agent 的簡短任務：「以 `examples/offline/tw-oco.toml` 為基礎，在我的工作目錄建立一張台股整股出場卡；列出觸發條件、價格與張數單位，執行離線 compile、check-target、正常與不應觸發的合成場景，回報檔案、指令、診斷及限制。不要使用真實帳戶或送出委託。」
