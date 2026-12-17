# Windows 桌面工作台

從原始碼建置需要 Python 3.13、uv、Node.js 和 npm、Rust 的 MSVC 工具鏈、Visual Studio C++ 建置工具及 WebView2 執行階段。以下命令在專案根目錄以 PowerShell 執行。

```powershell
uv sync --python 3.13 --locked --dev
npm.cmd --prefix frontend ci
.\Build-Steamer.cmd
.\Start-Steamer.cmd
```

`Build-Steamer.cmd` 會檢查 TypeScript、建置作者工坊前端，再編譯 Tauri 桌面程式。啟動器需要專案內的 `.venv`、`frontend/dist` 及建置出的 `steamer-desktop.exe`。

直接開啟驗收中心請使用 `.\Start-Acceptance-Window.cmd`。若已有 Python 環境和前端建置結果，也可以用 `.\Start-Acceptance.cmd` 啟動瀏覽器版。瀏覽器版結束時請按「關閉服務」。

本分支供原始碼測試。建置成功只代表相應檔案可產生，執行環境、平台簽章與券商連線仍需分別驗證。
