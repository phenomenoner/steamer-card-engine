# 貢獻指南

感謝參與。卡片貢獻請先參考 [作者快速入門](docs/designs/card-quickstart.md)、[作者指南](docs/designs/card-authoring.md)及 [Card 規格](docs/CARD_SPEC.md)。指南中的設計提案與已實作的離線範例要分開看；不要將紙上回放描述成真實交易或上線驗證。

## 提交範例

以可重現、可分享的合成資料為優先。卡、Deck、目標與場景可參考 [`examples/offline/`](examples/offline/) 的現有格式：卡參考 `tw-oco.toml`，Deck 參考 `tw-oco-deck.toml`，目標與場景分別參考 `tw-fixture-v1.json` 和 `tw-oco-exit.json`。說明規則、單位、綁定、輸入來源、預期結果、適用範圍及最低相容引擎版本；提供正常與拒絕或不觸發的情境。

貢獻者須有權提交和再散布所有素材；如使用第三方素材，附來源、版本、授權條款及必要署名，確認與本專案 [MIT 授權](LICENSE)相容。合成資料也請標明為合成。不要提交帳號、憑證、真實持倉、私人行情錄製或其他無權公開的資料；錄製資料的衍生投影仍可能敏感，參考[投影限制](docs/designs/demo-fixture-provenance.md)。無法確認權利或公開範圍時，使用自行合成的資料。

## 本機及 CI 驗證

安裝 Python 3.13 與 [uv](docs/SETUP.md)，從儲存庫根目錄執行下列命令；與工作流程的安裝及測試命令相同。首次同步可能需要下載鎖定依賴；依賴已在本機快取時可設定環境變數 `UV_OFFLINE=true` 執行同步。測試命令本身使用離線模式，不需要券商、SDK、憑證或服務。

```sh
uv sync --python 3.13 --locked --dev
uv run --offline --locked pytest -q tests/test_offline_workflow.py tests/test_compiler_contract.py tests/test_target_capabilities.py
```

這組檢查使用現有 fixture，包含 CLI 的正向編譯、目標檢查與可重現回放，以及 `UNIT_MISMATCH`（exit 3）修正和 `SYMBOL_UNSUPPORTED`（exit 4）負例；另檢查計畫指紋與目標能力。新增或修改範例時，還需依快速入門對自己的卡和場景實際執行 compile、check-target、replay，並增加或調整能區分新行為的測試；上述固定測試並不自動驗證任意新增檔案的授權或內容。

儲存庫中的 [workflow](.github/workflows/offline-fixtures.yml) 提供相同命令供 CI 執行；提交本機檔案本身不表示託管 CI 已經執行或通過。回報命令和結果，並註明未覆蓋的情境。

## 相容與維護

保持既有範例及 CLI 的可觀察行為，包含 JSON 狀態、診斷、退出碼及離線回放的意義；需要不相容變更時，說明受影響的卡／計畫／目標／場景、遷移方式與版本相容範圍，更新文件和對應回歸測試。不要只改預期值讓測試通過。變更範例時同步檢查範例引用、來源與授權、預期結果及作者文件；若維護範圍或資料權利失效，標示限制並由維護者決定替代或移除。請在貢獻說明中列出變更、執行的檢查、結果及已知限制。
