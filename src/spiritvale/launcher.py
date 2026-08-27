"""Windows launcher: start the server, open the browser, keep the window open.

Packaged as ``SpiritValeSubstat.exe`` by PyInstaller so players do not need
Python.  It is deliberately chatty on failure — a player who double-clicks an exe
that flashes and vanishes has no way to tell you what went wrong.
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

DEFAULT_PORT = 8770
HOST = "127.0.0.1"


def _bundled_root() -> Path:
    """Where the app's data lives.

    Under PyInstaller the code is unpacked to a temp dir that is wiped on exit,
    so the database and the editable YAML must sit next to the .exe instead —
    otherwise the player's recorded gear disappears when they close the window.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def _pick_port(preferred: int) -> int:
    """First free port at or after ``preferred``."""
    for candidate in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((HOST, candidate))
                return candidate
            except OSError:
                continue
    return preferred


def _prepare_environment() -> Path:
    root = _bundled_root()
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    os.environ.setdefault("SVSUB_DATABASE_URL", f"sqlite:///{data_dir / 'spiritvale.db'}")

    # Ship the tables beside the exe so players can edit them; fall back to the
    # copies inside the bundle when they have not been extracted.
    for name in ("class_weights.yaml", "potential_pools.yaml"):
        external = data_dir / name
        if external.exists():
            continue
        internal = Path(getattr(sys, "_MEIPASS", root)) / "data" / name
        if internal.exists():
            external.write_bytes(internal.read_bytes())

    weights = data_dir / "class_weights.yaml"
    if weights.exists():
        os.environ.setdefault("SVSUB_CLASS_WEIGHTS_PATH", str(weights))
    return root


def main() -> int:
    print("=" * 58)
    print("  SpiritVale 詞條評分伺服器")
    print("=" * 58)
    print()

    try:
        _prepare_environment()
        import uvicorn

        from .db import init_db

        init_db()
        port = _pick_port(int(os.environ.get("SVSUB_PORT", DEFAULT_PORT)))
        url = f"http://{HOST}:{port}/"

        print(f"  網頁介面： {url}")
        print(f"  API 文件： {url}docs")
        print()
        print("  瀏覽器會自動打開。要關閉請直接關掉這個黑色視窗，")
        print("  或按 Ctrl + C。")
        print()
        print("-" * 58)

        threading.Thread(
            target=lambda: (time.sleep(1.5), webbrowser.open(url)),
            daemon=True,
        ).start()

        uvicorn.run("spiritvale.api.app:app", host=HOST, port=port, log_level="warning")
        return 0

    except KeyboardInterrupt:
        print("\n  已關閉。")
        return 0
    except Exception as exc:
        print()
        print("  啟動失敗：", exc)
        print()
        import traceback

        traceback.print_exc()
        print()
        print("  請把上面整段訊息回報給作者。")
        input("  按 Enter 關閉...")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
