"""Local web panel. Binds to 127.0.0.1.

GET  /                   the panel
GET  /events             live updates (Server-Sent Events)
GET  /api/state          current game, analysis, advice, status
GET  /api/history        games, record by deck/class, your decks
GET  /api/crafting       what to craft next, which packs, extra copies
GET  /api/card?id=       the card inspector (card id or dbf id)
GET  /api/decks          your in-game decks with records; /api/deck?id=  one deck in detail; POST /api/deck/review {id}
GET  /img/<CardID>       card render (HearthstoneJSON art, cached)
POST /api/ask            ask again now
POST /api/provider       {"provider": "codex"|"claude"|"agy"|"none"}
POST /api/option         {"key": "auto"|"mode"|"auto_review", "value": ...}
POST /api/review         {"key": game key}  (background; report gamereview:<key>); /api/review/backlog {limit}
POST /api/playbook       {"action": "update"|"reset"}
POST /api/setup-logs     write Hearthstone's log.config if it is missing or incomplete
GET  /api/collection     set completion, dust, recent pulls;  POST /api/collection/refresh reads it now
GET  /api/search?q=&cls=&fmt=&cost=&type=&rarity=&set=&owned=   the card library
GET  /api/settings       every setting, paths, data freshness, player notes
POST /api/settings {key, value} | /api/settings/notes {text} | /api/settings/action {name: card_db|meta|collection|account|logs|test_ai}
GET  /api/economy        gold, packs, reward tracks, quests, pack advice; POST /api/economy/refresh | /api/economy/plan
GET  /api/meta?fmt=       meta decks (HSReplay) priced in your collection; /api/meta/deck?fmt=&id= one as a builder deck
POST /api/meta/refresh    re-fetch now; /api/meta/advise {fmt}  AI: which deck to build
GET  /api/sets | /api/builds | /api/build?id= | /api/report?key=
POST /api/build/save | delete | analyze | import {code} | export | ai {cls, fmt, strategy, focus, dust} | review
"""
from __future__ import annotations

import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

log = logging.getLogger("hearthai.server")
WEB = Path(__file__).resolve().parent / "web"


def make_handler(app):
    class H(BaseHTTPRequestHandler):
        server_version = "hearthai"

        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

        def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, default=str).encode(), "application/json")

        def _same_origin(self) -> bool:
            # Only the panel itself may press buttons (blocks other web pages posting to localhost).
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            return origin is None or origin.split("://", 1)[-1] == host

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._send(200, (WEB / "panel.html").read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/state":
                self._json(app.full())
            elif path == "/api/history":
                try:
                    from . import history
                    v = history.view(app.store.games(2000), [])
                    v["learning"] = app.learning.view()
                    v["unreviewed"] = len(app.unreviewed())
                    v["stats"] = app.store.stats()          # older shape, used by the home screen
                    v["decks"] = app.store.decks()
                    self._json(v)
                except Exception as e:
                    log.exception("history failed")
                    self._json({"error": str(e)})
            elif path == "/api/crafting":
                from . import crafting
                try:
                    out = crafting.view(app)
                except Exception as e:
                    log.exception("crafting failed")
                    out = {"error": str(e)}
                self._json(out)
            elif path == "/api/card":
                from . import mydecks
                qs = {k: v[0] for k, v in parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "").items()}
                try:
                    out = mydecks.card_detail(app, qs.get("id", "")) or {"error": "no such card"}
                except Exception as e:
                    log.exception("card failed")
                    out = {"error": str(e)}
                self._json(out)
            elif path in ("/api/decks", "/api/deck"):
                from . import mydecks
                qs = {k: v[0] for k, v in parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "").items()}
                try:
                    if path == "/api/decks":
                        out = {"decks": mydecks.listing(app.store, app.lib)}
                    else:
                        out = mydecks.detail(app, int(qs.get("id") or 0)) or {"error": "no such deck"}
                except Exception as e:
                    log.exception("api %s failed", path)
                    out = {"error": str(e)}
                self._json(out)
            elif path == "/api/match":
                from . import history
                qs = {k: v[0] for k, v in parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "").items()}
                g = app.store.game(qs.get("key", ""))
                self._json(history.detail(g, app.report(f"gamereview:{g['key']}")) if g else {"error": "no such game"})
            elif path == "/api/export/games.csv":
                from . import history
                body = history.to_csv(app.store.games(5000)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="hearthai-games.csv"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/api/settings":
                try:
                    out = app.settings_view()
                except Exception as e:
                    log.exception("settings failed")
                    out = {"error": str(e)}
                self._json(out)
            elif path == "/api/economy":
                try:
                    out = app.economy_view()
                except Exception as e:
                    log.exception("economy failed")
                    out = {"error": str(e)}
                self._json(out)
            elif path in ("/api/meta", "/api/meta/deck"):
                qs = {k: v[0] for k, v in parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "").items()}
                try:
                    if path == "/api/meta":
                        out = app.meta_view(qs.get("fmt", "Standard"))
                    else:
                        out = app.meta.deck(qs.get("fmt", "Standard"), qs.get("id", "")) or {"error": "no such deck"}
                except Exception as e:
                    log.exception("api %s failed", path)
                    out = {"error": str(e)}
                self._json(out)
            elif path in ("/api/collection", "/api/search", "/api/sets", "/api/builds", "/api/build", "/api/report"):
                qs = {k: v[0] for k, v in parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "").items()}
                try:
                    if path == "/api/collection":
                        out = app.collection_view()
                    elif path == "/api/search":
                        out = app.lib.search(qs)
                    elif path == "/api/sets":
                        out = {"sets": app.lib.sets(), "standard": app.lib.standard}
                    elif path == "/api/builds":
                        out = {"builds": [{**b, "size": sum(b["cards"].values())} for b in app.builds.list()]}
                    elif path == "/api/build":
                        b = app.builds.get(int(qs.get("id") or 0))
                        out = {**b, "analysis": app.lib.analyze(b), "report": app.report(f"review:{b['id']}")} if b else {"error": "no such deck"}
                    else:
                        out = app.report(qs.get("key", "")) or {}
                except Exception as e:
                    log.exception("api %s failed", path)
                    out = {"error": str(e)}
                self._json(out)
            elif path.startswith("/img/") or path.startswith("/art/"):
                art = path.startswith("/art/")
                body = app.image(path[5:], art=art)
                if body is None:
                    self._send(404, b"no image", "text/plain")
                else:
                    self._send(200, body, "image/jpeg" if art else "image/png", "max-age=604800")
            elif path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                q = app.hub.subscribe()
                try:
                    self.wfile.write(f"data: {json.dumps({'kind': 'full', 'data': app.full()}, default=str)}\n\n".encode())
                    self.wfile.flush()
                    while not app.stop.is_set():
                        msgs = app.hub.wait(q, 15)
                        if not msgs:
                            self.wfile.write(b": ping\n\n")
                        # Collapse bursts: only the newest state matters.
                        last_state = max((i for i, m in enumerate(msgs) if m.startswith('{"kind": "state"')), default=-1)
                        for i, m in enumerate(msgs):
                            if m.startswith('{"kind": "state"') and i != last_state:
                                continue
                            self.wfile.write(f"data: {m}\n\n".encode())
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    app.hub.unsubscribe(q)
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            if not self._same_origin():
                return self._json({"error": "forbidden"}, 403)
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
            except ValueError:
                body = {}
            path = self.path.split("?", 1)[0]
            if path == "/api/ask":
                app.ask_again()
            elif path == "/api/provider" and body.get("provider") in ("codex", "claude", "agy", "none"):
                app.set_provider(body["provider"])
            elif path == "/api/option":
                app.set_option(str(body.get("key")), body.get("value"))
            elif path == "/api/review" and body.get("key"):
                app.review(str(body["key"]))
                return self._json({"ok": True, "key": f"gamereview:{body['key']}"})
            elif path == "/api/review/backlog":
                return self._json({"ok": True, "n": app.review_backlog(int(body.get("limit") or 10))})
            elif path == "/api/playbook":
                if body.get("action") == "reset":
                    app.learning.reset()
                    return self._json({"ok": True})
                return self._json({"ok": app.learning.maybe_update(force=True), "pending": app.learning.pending()})
            elif path == "/api/settings":
                return self._json(app.set_setting(str(body.get("key")), body.get("value")))
            elif path == "/api/settings/notes":
                return self._json(app.save_notes(str(body.get("text") or "")))
            elif path == "/api/settings/action":
                try:
                    return self._json(app.action(str(body.get("name")), body.get("arg")))
                except Exception as e:
                    log.exception("action failed")
                    return self._json({"ok": False, "error": str(e)})
            elif path == "/api/overlay":
                return self._json(app.overlay(str(body.get("action") or "toggle")))
            elif path == "/api/setup-logs":
                return self._json(app.setup_logging())
            elif path.startswith("/api/collection/") or path.startswith("/api/build/") or path.startswith("/api/economy/") \
                    or path in ("/api/deck/review", "/api/meta/advise") \
                    or path == "/api/meta/refresh":
                try:
                    return self._json(self._builder(path, body))
                except Exception as e:
                    log.exception("api %s failed", path)
                    return self._json({"ok": False, "error": str(e)})
            else:
                return self._json({"error": "unknown"}, 404)
            self._json({"ok": True})

        def _builder(self, path: str, body: dict) -> dict:
            if path == "/api/collection/refresh":
                return app.collection.refresh()
            if path == "/api/economy/refresh":
                return app.economy.refresh()
            if path == "/api/economy/plan":
                return {"ok": True, "key": app.economy_plan()}
            if path == "/api/meta/advise":
                return {"ok": True, "key": app.meta_advice(str(body.get("fmt") or "Standard"))}
            if path == "/api/meta/refresh":
                v = app.meta.view(str(body.get("fmt") or "Standard"), force=True)
                return {"ok": not v.get("error"), "error": v.get("error")}
            if path == "/api/build/save":
                return {"ok": True, "id": app.builds.save(body)}
            if path == "/api/build/delete":
                app.builds.delete(int(body.get("id") or 0))
                return {"ok": True}
            if path == "/api/build/analyze":
                return app.lib.analyze(body)
            if path == "/api/build/import":
                return {"ok": True, "deck": app.lib.from_code(str(body.get("code") or ""))}
            if path == "/api/build/export":
                return {"ok": True, "code": app.lib.to_code(body)}
            if path == "/api/build/ai":
                return {"ok": True, "key": app.ai_build(body)}
            if path == "/api/deck/review":
                return {"ok": True, "key": app.deck_review(int(body.get("id") or 0))}
            if path == "/api/build/review":
                return {"ok": True, "key": app.ai_review(body)}
            return {"ok": False, "error": "unknown"}

    return H


def serve(app, host: str, port: int) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    return httpd
