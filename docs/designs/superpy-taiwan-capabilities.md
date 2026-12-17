# SuperPy 台股接入能力與回報來源

核對日期 2026-12-09。凱基發布頁列出 SuperPy 2.1.4。這份能力表使用官方文件及該版本的 wheel 靜態檢查，wheel SHA-256 為 `8d5f55c3435960017dbd541ef5f6f578898345fc9565de6815ce63b89b18d628`。檢查讀取套件內容及 Python AST，實際帳戶資格需另行核對。 [凱基發布頁](https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/version) · [2.1.4 套件檔案](https://pypi.org/project/kgisuperpy/2.1.4/#files)

## 接入面

| 用途 | 凱基介面與證據 | 工作台要驗的事情 |
| --- | --- | --- |
| 會話、帳戶及 CA | 官方登入、帳戶選擇與初始化說明。2.1.4 有 login 與個別台股 facade 的裝配程式。 [登入文件](https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/inAccount) · [交易帳戶](https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/setTransaction) | 登入、選帳、CA、帳務查詢、報價、訂閱及下單權限各有獨立狀態。先以分段的假 SDK 走失敗及重啟情境。 |
| 原始行情 | `SWQuote.subscribe(symbol, odd)`、callback、事件及訂閱清單可在 2.1.4 輸入點辨識。 [原始行情文件](https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/member) | 同一帳戶共用訂閱，標的與整零股隔離。試撮、未明及過期行情不推進交易規則。已有 BubbleExit 投影證據。 |
| 加值 Tick／五檔 | 2.1.4 可辨識 `Quote.subscribe_tick`、`subscribe_bidask`、取消及清單方法。官網會員權益列尊爵最多 9 連線／每線 100 檔，菁英最多 3 連線／每線 50 檔。 [會員權益與 Quote 文件](https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/member) | 預算用能力 profile 實參，假 SDK 使用小額配置驗去重與上限，實機核對帳戶等級與服務資格。五檔和成交通過獨立的時效判定。 |
| 快照、盤中後資料與報表 | `Data.get_snapshots`、`Data.get`、`MSMP` 文件列在會員目錄，2.1.4 可辨識 Data 呼叫。 [Data／MSMP 文件](https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/member) | 明確標記快照時間、衍生資料與品項來源。只有可對帳、可重現的資料進研究；策略用的即時回放沿自己的資料 profile。 |
| 帳務 | `Account.InventorySum`、`Inventory`、`SettleAmt`、`RealizePL`；2.1.4 的台股帳務組裝與方法形狀可辨識。 [帳務文件](https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/member) | 庫存、交割、損益、券商委託以及應用端模擬部位各依來源和查詢時間顯示。明確選帳與查詢資格待實機。 |
| 委託及回報 | 2.1.4 查見 `Order.create_order`、`update_order`、`cancel_order`、`set_event`，以及快取查詢與回報方法。 [委託文件](https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/orderCreate) · [事件欄位](https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/eventObject) | 本機只建立紙上意圖與效果，另行核對測試環境及正式環境的識別、送改撤、拒絕和待核對。 |

## 對帳欄位及匹配界線

| 觀察來源 | 已有欄位 | 工作台處置 |
| --- | --- | --- |
| 本機請求 | 當次會話世代、帳戶、交易日、動作、標的、股張模式、意圖 ID | 本機生成的意圖 ID 用來去重與追蹤。需有經驗證的中繼關聯才能對到後續券商回報。 |
| SDK callback `Event` | `task`、`status`、`seqno`、`order_id`、`ts`。官方的 Pending 範例缺委託號，成功才出現委託號。 [事件欄位](https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/eventObject) | 區分 callback 的操作狀態與整筆委託狀態。序號長度或型態差異保留原值，沒有可靠關聯時等待對帳。 |
| SDK 快取 `Trade` | `order.order_id`、`order_status.nid`、`operations`，及成交明細的 `reportseq`。 [Trade 欄位](https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/tradeObject) | 快取或報表到達順序不足以決定真實事件順序。快取缺單或狀態空白須記錄資料缺口，避免推論拒絕或重送。 |
| 券商 `Account.OrderReport` | `BrokerId`、`Account`、`TradeDate`、`OrderNo`、`CNT`、`CNTN`、`OrdLot`、`OrderFunc`、`ReportTimeN`。 [委託報表](https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/accountOrderReport) | 候選委託以帳戶、券商、交易日及委託號限縮，保留請求及回報各自的序號。按來源識別新單、改量、改價與撤單。 |
| 券商 `Account.ExecReport` | `OrderNo`、`MarketNo`／`MarketNoN`、`DealQty`／`DealQtyN`、`SumQtyN`、回報時間、交易日。 [成交報表](https://superpy.kgieworld.com.tw/kgipythonapi/guide/tw/accountExecReport) | 個別成交與累積量分開。去重沿可追溯的成交識別，價量相同仍可能是兩筆成交。欄位等價及股張轉換按市場、SDK、盤別與帳戶核對。 |

介面表只說明指定 SDK 版本的輸入點和欄位契約。可用[行情投影](demo-fixture-provenance.md)和[例外事件投影](demo-fault-provenance.md)重建離線案例。帳戶權限、即時連線與回報歸屬仍須分別驗證。
