import sys
import threading

import webview

from mediavault.api import Api
from mediavault.engine import Engine
from mediavault.paths import DB_FILE, LINUX, WEB_DIR, ensure_dirs
from mediavault.store import Store
from mediavault.tools import Tools


def main() -> None:
    ensure_dirs()
    store = Store(DB_FILE)
    tools = Tools(store)
    engine = Engine(store, tools)
    api = Api(store, tools, engine)
    window = webview.create_window("MediaVault", str(WEB_DIR / "index.html"), js_api=api,
                                   width=1000, height=760, min_size=(560, 480),
                                   background_color="#D9E0E6", text_select=True)
    api._window = window

    # Closing pauses running downloads; they can be resumed next time.
    window.events.closed += engine.close

    def prepare():
        tools.startup()
        engine.pump()
    threading.Thread(target=prepare, daemon=True).start()
    webview.start(gui="qt" if LINUX else None, debug="--debug" in sys.argv)
    engine.close()


if __name__ == "__main__":
    main()
