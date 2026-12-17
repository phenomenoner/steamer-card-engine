# 交易驗收範圍

程式庫包含委託、回報處理及出場控制的原始碼。公開測試範例只提供已過期的日期與示範金額。分支沒有隨附正式站核准資料、操作帳戶或可供沿用的授權。請使用離線測試檢查行為。

```sh
uv run --offline --locked pytest -q tests/test_live_acceptance.py tests/test_live_approval.py tests/test_live_contract_edges.py tests/test_live_expiry.py
```

這些案例使用替身與合成事件，涵蓋核准時序、重複操作、行情新鮮度、互斥出場與到期處理。部分原生桌面或 SDK 案例需要相應環境，請另查測試的略過原因。

真正的交易須分開核實環境、帳戶、當日商品與交易資格、資金和額度，並由操作者當次明確核准。限價單可能無法成交，停損觸發與預估成本都不能保證最終損益。狀態不明時，先向券商核對在途委託、成交及持倉，避免重複操作。
