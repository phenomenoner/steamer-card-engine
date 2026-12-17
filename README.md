# Steamer Card Engine

Steamer 是搭配 SuperPy 的策略執行引擎。使用者與 AI 可以把選股條件、進出場規則、數量限制與回報處理組成策略，先驗證規格，再用可重播的事件檢查每個動作。

這個測試分支提供 Python 引擎、前端、Windows Tauri 工作台及驗收中心的原始碼。從離線範例開始即可，不需要券商帳戶。桌面安裝檔、SuperPy SDK、私人錄製資料及交易授權均未隨附。

## 從一組策略開始

安裝 Python 3.13 和 [uv](https://docs.astral.sh/uv/) 後，在專案根目錄執行以下命令。首次安裝會依 `uv.lock` 下載套件。

```sh
uv sync --python 3.13 --locked --dev
uv run --offline --locked pytest -q tests/test_offline_workflow.py tests/test_compiler_contract.py tests/test_target_capabilities.py
```

接著依[作者快速入門](docs/designs/card-quickstart.md)編譯一組二擇一出場策略、核對目標能力並重播。把輸入單位改錯再修正，即可觀察編譯器如何回報問題。

| 想做的事 | 從這裡開始 |
| --- | --- |
| 組合台股策略 | [卡牌目錄](docs/designs/taiwan-card-catalog.md) · [離線範例](examples/offline/) |
| 讓 AI 撰寫策略並驗證分支 | [作者工坊](docs/designs/workbench-v4-authoring.md) · [自動驗證](docs/designs/workshop-verification.md) · [作者指引](.agents/skills/steamer-authoring/SKILL.md) |
| 比對模擬結果與 SDK 的能力 | [SuperPy 模擬範圍](docs/designs/superpy-simulation.md) · [驗收中心](docs/designs/superpy-acceptance.md) |
| 在 Windows 開啟工作台 | [建置及啟動說明](docs/designs/tauri-workbench.md) |
| 了解底層設計 | [執行流程](docs/designs/strategy-workbench.md) · [研究資料介面](docs/designs/research-data-interface.md) · [產品方向](ROADMAP.md) |

## 交易與資料邊界

離線測試使用合成事件。唯讀驗收另需相容的 SDK 和本人登入。程式碼包含能對接券商的交易介面，公開範例中的指定日已過期，沒有生效中的正式站快捷設定。請先閱讀[交易驗收範圍](docs/designs/superpy-trade-acceptance.md)。

本機設定、帳務資料、憑證、錄製檔和診斷包請留在儲存庫外。提交前請閱讀[貢獻指南](CONTRIBUTING.md)。原始碼採 [MIT 授權](LICENSE)。
