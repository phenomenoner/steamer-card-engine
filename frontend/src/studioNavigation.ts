export const stages = [
  ["catalog", "組合目錄", "layers"], ["settings", "批次設定", "sliders"], ["check", "啟動預檢", "check"],
  ["run", "執行監控", "activity"], ["research", "組合研究", "chart"], ["import", "匯入設定", "import"],
  ["acceptance","驗收中心","check"],
] as const;
export const toolsMenu = [
  ["workshop", "發明工坊", "workshop"], ["workbench", "單卡回放", "play"], ["history", "歷史比較", "chart"],
  ["deck", "Deck 接線", "nodes"], ["paper", "紙上日誌", "book"], ["cards", "標準卡", "layers"], ["operator", "紙上操作", "sliders"],
] as const;
export type Stage = typeof stages[number][0];
export type ToolView = typeof toolsMenu[number][0];
export function readLocation(): {view:"v3" | ToolView; stage:Stage} {
  const [view, sub] = window.location.hash.slice(1).split("/");
  const tool = toolsMenu.find(([key]) => key === view);
  return {view:tool ? tool[0] : "v3", stage:stages.find(([key]) => key === sub)?.[0] ?? "catalog"};
}
export const stageLink = (stage:Stage) => stage === "catalog" ? "#v3" : "#v3/" + stage;
