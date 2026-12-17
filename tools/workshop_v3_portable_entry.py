"""Run the bundled V3 API on loopback; data is stored outside the package."""
import os
from pathlib import Path
import uvicorn

if __name__ == "__main__":
    from steamer_card_engine.dashboard.api import create_app

    data = Path(os.environ.get("STEAMER_V3_DATA") or Path(os.environ["LOCALAPPDATA"]) / "SteamerWorkbenchV3")
    data.mkdir(parents=True, exist_ok=True)
    os.environ["STEAMER_V3_DATA"] = str(data)
    os.environ.setdefault("STEAMER_WORKSHOP_DATABASE", str(data / "workshop.sqlite3"))
    app = create_app()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=int(os.environ.get("STEAMER_V3_PORT", "8000"))))
    app.state.workshop_v3_shutdown = lambda: setattr(server, "should_exit", True)
    server.run()
