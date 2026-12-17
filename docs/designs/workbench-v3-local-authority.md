# 第三代本機 API 權限邊界

這份契約與 `workshop_v3_auth.py` 提供本機 API 的權限判斷原語；不建立服務、不授予交易或外部連線權限，也不宣稱現有服務已接入。每個資料目錄由服務持有排他寫入鎖，所有客戶端經同一服務寫入；鎖、憑證發放與服務生命週期由本機服務實作和驗證。

## 角色與入口

- 啟動時 `LocalAuthority.issue(frozenset(hosts), frozenset(origins))` 建立互異的操作者與作者會話 bearer token。僅經可信本機啟動／附著機制將對應 token 交給客戶端；不得寫入網址、日誌或 Agent 文字。重啟重新發放，撤銷和安全傳遞由宿主實作。無 token 的讀寫均拒絕。
- 每個路由由服務端固定選擇能力，不能從請求 body、Agent 文字、客戶端聲稱的角色或權限推導。作者只允許 `catalog`, `compile`, `dry_run`, `propose`；操作者只允許 `read`, `settings`, `preflight`, `start`, `control`, `paper`, `diagnostics`。例如作者查目錄走 `catalog`，操作者查目錄走 `read`；授權後仍須進行業務驗證、修訂與效果檢查。
- `authorize(peer=..., host=..., origin=..., authorization=..., capability=..., body_size=..., identifier=...)` 回傳 `Decision(allowed, reason, role)`。服務必須從實際連線取得 peer（不可信任 forwarded header），從唯一原始 Host／Origin／Authorization header 取值，拒絕重複 header。peer 限 IP loopback，Host 與設定精確相符；有 Origin 時必須是設定中精確允許的 HTTP origin，無 Origin 的 CLI 仍須持有 token。禁止信任 `null`、萬用來源及任意網頁。設定使用實際端口的規範小寫值，不從請求自動新增白名單。
- `MAX_BODY_BYTES` 為 1 MiB；服務要在讀取串流時即限量，並以實際接收的 byte 數（非僅 Content-Length）傳入。`valid_identifier` 限 1–128 個 ASCII 字元，首字元為英數，其餘僅英數、`.`、`_`、`-`；不得拿識別碼直接當作檔案路徑。服務還需按各路由限制結構、數量、巢狀深度與執行成本，拒絕無法辨認的欄位和權限宣稱。
- 每次拒絕以固定 `reason` 與可選已驗證 `role` 寫入有界稽核；不得記錄 token、Authorization、完整 URL、body 或未經清理的 Agent 文字。稽核儲存、輪替、時間與請求識別由服務實作。任何 Agent 文字都是資料，不能改寫路由能力、策略、權限或主機指令。

## 宿主與演練

Tauri 的最小 IPC 只處理啟動、附著及必要宿主操作；業務操作仍走同一 API，禁止通用 shell、任意檔案或自選能力橋接。預期先測 CLI／Web 先啟動或附著、版本握手與唯一寫入，再測 Tauri 接回、CSP、來源與 IPC 拒絕；本原語測試並不證明上述整合已完成。

作者演練使用引擎建立的唯讀 fixture 和獨立有界資源，限制時間、記憶體、併發及輸出，超限拒絕或排隊；不提供活動帳本、運行訂閱或實際通知出口。結果由引擎重跑並標明來源，外來宣稱不能充作效果證據。此隔離、排程與限制尚需執行器實作及對抗測試；角色字串本身不構成沙箱。

同一 OS 身分的任意程序在主機信任範圍內，可能讀取可存取的憑證或操作同身份資源；此設計不宣稱抵抗該身分下的惡意程序。不同身分隔離取決於實際宿主配置和證據。Loopback、Origin 與 token 只能支持已測端點和憑證的有限主張；券商、供應商和正式效果仍需各自授權。
