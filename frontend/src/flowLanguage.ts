import type {Json} from "./workbenchV3Api";

const effectNames: Record<string, string> = {
  selection: "篩選標的", account_view: "核對部位", signal: "判斷訊號",
  paper_order: "紙上委託", local_notification: "本機通知",
};

const payloadNames: Record<string, string> = {
  PoolSnapshot: "候選清單", AccountPositionView: "持倉清單", StrategyPositionView: "策略持倉",
  SignalEvent: "交易訊號", Intent: "紙上委託結果", PaperOrderRef: "紙上委託紀錄",
  ConditionalSignal: "條件命中紀錄", OrderProgress: "母單成交進度", TradingCalendar: "有效交易日",
  StageReceipt: "執行結果", Notification: "通知內容",
};

export function flowPayload(type?: string): string {
  return payloadNames[type ?? ""] ?? "卡牌資料";
}

export function flowEffect(card?: Json): string {
  return effectNames[card?.effect] ?? "處理資料";
}

export function cardExplanation(node: Json, card?: Json): string {
  const p = node.values ?? {};
  switch (node.card) {
    case "inventory": return "核對紙上帳戶中分配給這個策略的持倉，列出可供後續卡牌檢查的部位。";
    case "intraday": return "從已分配的持倉中，挑出有當日成交紀錄的標的。";
    case "liquidity": return `從股價至少 ${p.min} 元的標的中，依流動性選出最多 ${p.count} 檔。`;
    case "watchlist": return `從固定自選清單取出最多 ${p.count} 檔標的。`;
    case "shortPool": return `從具當沖資格、股價介於 ${p.min} 至 ${p.max} 元的標的中，選出最多 ${p.count} 檔。`;
    case "touch": return `追蹤候選清單中的報價。股價達到 ${p.price} 元時，提出 ${p.lots} 張的紙上買單。`;
    case "volume": return `追蹤候選清單。股價達到 ${p.price} 元且當筆成交量至少 ${p.quantity} 張時，提出 ${p.lots} 張的紙上買單。`;
    case "exit": return `逐筆檢查多單持倉。淨獲利達 ${p.profit}%、淨虧損達 ${p.stop}%，或時間到 13:27 時，依可成交量提出紙上賣單。`;
    case "timed": return `從 13:${String(p.minute).padStart(2, "0")} 起，檢查仍持有的多單，依可成交量提出紙上賣單。`;
    case "imbalance": return `行情覆蓋率達 ${p.coverage}% 後，檢查五檔買賣量。連續三次符合假強條件時，送出標的與支撐價。`;
    case "short": return `收到有效訊號後，等成交價與買價雙雙跌破支撐，再按預算提出 ${p.lots} 張的紙上賣單。`;
    case "ownership": return "依紙上委託核對成交，找出歸屬這個策略的空單部位。";
    case "cover": return `追蹤策略空單。淨獲利達 ${p.profit}%、淨虧損達 ${p.stop}%，或時間到 13:27 時，依可成交量提出紙上回補單。`;
    case "journal": return "把前一張卡的執行結果記錄為本機通知。";
    default: return card?.description || "依這張卡牌的設定處理資料。";
  }
}
