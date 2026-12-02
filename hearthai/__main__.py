"""HearthAI: live advice for Hearthstone in a local web panel.

  python3 -m hearthai                  run (panel at http://127.0.0.1:47390/)
  python3 -m hearthai --logs DIR       follow a different log folder (e.g. a saved game)
  python3 -m hearthai --provider none  no AI calls (dry run)
  python3 -m hearthai state            print the current game once and exit
  python3 -m hearthai overlay          open the on-top mini panel, or hide/show it (bind this to a key)
  python3 -m hearthai setup            turn on the Hearthstone logs HearthAI needs (restart the game after)
"""
from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
import webbrowser
from pathlib import Path

from .app import App, load_config


def main() -> None:
    ap = argparse.ArgumentParser(prog="hearthai", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="run", choices=["run", "state", "setup", "overlay"])
    ap.add_argument("--logs", help="log folder to follow (default: the newest Hearthstone session)")
    ap.add_argument("--config", help="config file (default ~/.config/hearthai/config.json)")
    ap.add_argument("--provider", choices=["codex", "claude", "agy", "none"], help="override the AI provider")
    ap.add_argument("--port", type=int)
    ap.add_argument("--open", action="store_true", help="open the panel in a browser")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    cfg_path = Path(a.config) if a.config else None
    cfg = load_config(cfg_path)
    if a.provider:
        cfg["provider"] = a.provider
    if a.port:
        cfg["port"] = a.port
    if a.cmd == "overlay":
        from .overlay import toggle
        r = toggle(cfg)
        if not r.get("ok"):
            sys.exit(f"hearthai overlay: {r.get('error')}")
        return
    app = App(cfg, Path(a.logs) if a.logs else None, cfg_path)

    if a.cmd == "setup":
        r = app.setup_logging()
        print(json.dumps(r, indent=1))
        if r.get("changed"):
            print("log.config written: restart Hearthstone so it starts logging.")
        return
    if a.cmd == "state":
        d = app._log_dir()
        if not d:
            sys.exit("No Hearthstone logs found")
        app.follower.dir = None
        for name, lines in app.follower.read().items():
            for line in lines:
                (app.power if name == "Power.log" else app.decks).feed(line)
        app.catching_up = True
        app.refresh()
        print(json.dumps(app.full(), indent=1, default=str))
        return

    if app.log_config is not None and app.setup_logging().get("changed"):
        logging.warning("Wrote Hearthstone's log.config; restart Hearthstone so it starts logging games.")
    from .server import serve
    app.start()
    port = cfg.get("port", 47390)
    httpd = serve(app, "127.0.0.1", port)
    url = f"http://127.0.0.1:{port}/"
    logging.info("HearthAI panel at %s (AI: %s)", url, app.provider.label())
    if a.open:
        webbrowser.open(url)
    # shutdown() waits for serve_forever, which runs on this thread: call it from another one.
    signal.signal(signal.SIGTERM, lambda *_: (app.stop.set(), threading.Thread(target=httpd.shutdown, daemon=True).start()))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop.set()


if __name__ == "__main__":
    main()
