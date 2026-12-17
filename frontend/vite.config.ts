import { readFileSync } from "node:fs";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { parse } from "smol-toml";

// UI defaults are built from the same card file the Python compiler reads at replay time.
const card = parse(readFileSync(new URL("../examples/offline/tw-oco.toml", import.meta.url), "utf8"));
const params = card.parameters as Record<string, { default: string | number }>;

export default defineConfig({
  plugins: [react()],
  define: {
    __OCO_DEFAULTS__: JSON.stringify({
      takeProfit: params.take_profit.default,
      stopLoss: params.stop_loss.default,
      exitPrice: params.exit_price.default,
      lots: params.lots.default
    })
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: { "/api": "http://127.0.0.1:8000" }
  }
});
