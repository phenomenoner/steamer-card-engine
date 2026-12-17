"""Run the V4 API on loopback with a separate, overridable data directory."""
import os
from pathlib import Path
import uvicorn

if __name__ == "__main__":
    local = Path(os.environ["LOCALAPPDATA"])
    data = Path(os.environ.get("STEAMER_V4_DATA") or local / "SteamerWorkbenchV4").resolve()
    if data == (local / "SteamerWorkbenchV3").resolve():
        raise SystemExit("請在第四代使用獨立資料目錄，升級時複製已備份的資料。")
    data.mkdir(parents=True, exist_ok=True)
    os.environ["STEAMER_V4_DATA"] = str(data)
    os.environ["STEAMER_V3_DATA"] = str(data)
    os.environ["STEAMER_WORKSHOP_DATABASE"] = str(data / "workshop.sqlite3")
    os.environ["STEAMER_WORKSHOP_V4"] = "1"
    os.environ["STEAMER_V3_PORT"] = "8040"
    from steamer_card_engine.dashboard.api import create_app
    app = create_app()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8040))
    app.state.workshop_v3_shutdown = lambda: setattr(server, "should_exit", True)
    server.run()
