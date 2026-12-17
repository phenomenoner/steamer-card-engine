# 離線驗證

[快速入門](card-quickstart.md)示範如何編譯卡牌、驗證單位、核對執行目標及重播固定事件。公開 CI 執行的命令列在[貢獻指南](../../CONTRIBUTING.md)。

檢查自訂策略時，先用[作者工坊](workbench-v4-authoring.md)取得草稿與編譯結果，再依[驗證操作](workshop-verification.md)產生或提供情境。對照輸入、觸發順序、未觸發原因、委託意圖及模擬成交。請保留可重現的最小合成案例。

需要完整的本機原始碼檢查時，可在完成環境同步後執行 `uv run --offline --locked pytest -q -ra tests`。具備平台、選用 SDK 或本機工具需求的案例可能略過。略過的測項仍需在相應環境驗證。
