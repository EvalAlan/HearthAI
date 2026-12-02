"""Always-on-top mini panel for Wayland: a layer-shell overlay window (above other windows, including
fullscreen games) showing the panel's ?mini page. It never takes keyboard focus, so Hearthstone keeps it.

    python3 -m hearthai.overlay [--edge right|left] [--width 420] [--height 0] [--output DP-2] [--opacity 0.95]

Running it again while it's open toggles it (hide/show), so it can be bound to a keyboard shortcut.
Needs GTK 4, gtk4-layer-shell and WebKitGTK 6 (Arch: gtk4-layer-shell webkitgtk-6.0) and a compositor with
layer-shell (COSMIC, KDE, Hyprland, Sway, niri...; not GNOME)."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

LIB = "/usr/lib/libgtk4-layer-shell.so"
APP_ID = "io.github.evalalan.HearthAI.Overlay"
UNIT = "hearthai-overlay"
DEFAULTS = {"edge": "right", "width": 380, "output": None, "opacity": 0.96, "mode": "overlay"}
BAR, MIN_W, MIN_H = 24, 260, 220
ALPHAS = (1.0, 0.85, 0.7, 0.55, 0.4)
PLACE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "hearthai" / "overlay.json"


def _load_place() -> dict:
    """Where you last dragged the overlay and how big you made it."""
    try:
        d = json.loads(PLACE.read_text())
        out = {k: int(v) for k, v in d.items() if k in ("x", "y", "w", "h")}
        if isinstance(d.get("alpha"), (int, float)):
            out["alpha"] = float(d["alpha"])
        if isinstance(d.get("output"), str):
            out["output"] = d["output"]
        return out
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _save_place(pos: dict) -> None:
    try:
        PLACE.parent.mkdir(parents=True, exist_ok=True)
        tmp = PLACE.with_suffix(".tmp")
        tmp.write_text(json.dumps({**{k: int(pos[k]) for k in ("x", "y", "w", "h")}, "output": pos.get("output"),
                                   "alpha": pos.get("alpha")}))
        tmp.replace(PLACE)
    except OSError:
        pass


def toggle(cfg: dict, action: str = "toggle") -> dict:
    """action "toggle" (the keyboard shortcut, `hearthai overlay`): open the overlay, or hide/show it if it's open.
    "open" (Pop out): a fresh overlay, replacing one that's open or hidden. "close": close it.
    It runs in its own systemd user unit when available, so restarting or updating HearthAI leaves it open."""
    o = {**DEFAULTS, **(cfg.get("overlay") or {})}
    out = o.get("output")
    cmd = [sys.executable, "-m", "hearthai.overlay", "--edge", str(o["edge"]), "--width", str(int(o["width"])),
           "--opacity", str(o["opacity"]), "--mode", "window" if o.get("mode") == "window" else "overlay", "--url", f"http://127.0.0.1:{cfg.get('port', 47390)}/?mini&overlay"]
    if out:
        cmd += ["--output", str(out)]
    root = str(Path(__file__).resolve().parent.parent)
    run = lambda c, t=10: subprocess.run(c, capture_output=True, text=True, timeout=t, cwd=root)
    last = lambda s: " ".join([ln for ln in (s or "").splitlines() if ln.strip() and "Vulkan" not in ln][-3:])
    try:
        if shutil.which("systemd-run") and shutil.which("systemctl"):
            active = run(["systemctl", "--user", "is-active", "--quiet", UNIT]).returncode == 0
            if action == "close":
                if active:
                    run(["systemctl", "--user", "stop", UNIT])
                return {"ok": True, "closed": True}
            if active and action == "open":
                run(["systemctl", "--user", "stop", UNIT])
                active = False
            if active:
                # Running: a second launch hands "activate" to it over D-Bus (it hides/shows itself) and exits.
                r = run(cmd, 15)
                return {"ok": True, "toggled": True} if r.returncode == 0 else \
                    {"ok": False, "error": last(r.stderr or r.stdout) or f"exit {r.returncode}"}
            run(["systemctl", "--user", "reset-failed", UNIT])
            r = run(["systemd-run", "--user", "--quiet", "--collect", f"--unit={UNIT}",
                     f"--working-directory={root}", "--description=HearthAI mini panel overlay", *cmd])
            if r.returncode != 0:
                return {"ok": False, "error": last(r.stderr) or "systemd-run failed"}
            time.sleep(2.5)
            if run(["systemctl", "--user", "is-active", "--quiet", UNIT]).returncode == 0:
                return {"ok": True, "opened": True}
            j = run(["journalctl", "--user", "-u", UNIT, "-n", "20", "--no-pager", "-o", "cat"]).stdout
            return {"ok": False, "error": last(j) or "the overlay exited"}
        # No systemd: a plain detached process (close and a fresh open aren't possible here; it toggles).
        if action == "close":
            return {"ok": False, "error": "closing the overlay needs systemd; use the keyboard shortcut to hide it"}
        p = subprocess.Popen(cmd, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             stdin=subprocess.DEVNULL, start_new_session=True, text=True)
        try:
            code = p.wait(timeout=2.5)
        except subprocess.TimeoutExpired:
            return {"ok": True, "opened": True}
        return {"ok": True, "toggled": True} if code == 0 else {"ok": False, "error": last(p.stderr.read()) or f"exit {code}"}
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "error": str(e)}


def _preload() -> None:
    """gtk4-layer-shell must be loaded before libwayland-client, so re-exec with it preloaded."""
    if LIB in os.environ.get("LD_PRELOAD", "") or not os.path.exists(LIB):
        return
    env = dict(os.environ, LD_PRELOAD=(LIB + " " + os.environ.get("LD_PRELOAD", "")).strip())
    os.execvpe(sys.executable, [sys.executable, "-m", "hearthai.overlay", *sys.argv[1:]], env)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hearthai-overlay", description="Always-on-top HearthAI mini panel (Wayland).")
    ap.add_argument("--edge", choices=("right", "left"), default="right")
    ap.add_argument("--width", type=int, default=380, help="starting width (until you resize it)")
    ap.add_argument("--height", type=int, default=0, help="starting height; 0 = 560 px (until you resize it)")
    ap.add_argument("--margin", type=int, default=0)
    ap.add_argument("--output", default=None, help="monitor connector, e.g. DP-2 (default: the compositor's choice)")
    ap.add_argument("--opacity", type=float, default=0.96, help="starting opacity (until you change it on the bar)")
    ap.add_argument("--mode", choices=("overlay", "window"), default="overlay",
                    help="overlay: on top of everything, fullscreen Hearthstone included; window: a normal window you "
                         "drag like any other (fullscreen Hearthstone covers it)")
    ap.add_argument("--url", default="http://127.0.0.1:47390/?mini")
    a = ap.parse_args(argv)
    _preload()

    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gtk4LayerShell", "1.0")
    gi.require_version("WebKit", "6.0")
    from gi.repository import Gio, GLib, Gtk, Gtk4LayerShell as LS, WebKit

    if a.mode == "overlay" and not LS.is_supported():
        print("This compositor doesn't support layer-shell overlays (GNOME doesn't); "
              "open the mini panel in a browser instead: " + a.url, file=sys.stderr)
        return 2

    app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
    state = {"win": None}

    def build(app):
        win = Gtk.ApplicationWindow(application=app, title="HearthAI")
        layer = a.mode == "overlay"
        if layer:
            LS.init_for_window(win)
            LS.set_namespace(win, "hearthai")
            LS.set_layer(win, LS.Layer.OVERLAY)
            LS.set_keyboard_mode(win, LS.KeyboardMode.NONE)  # clicks work; Hearthstone keeps the keyboard
            LS.set_exclusive_zone(win, 0)                     # float over windows, don't push them aside
        mons = win.get_display().get_monitors()
        screens = lambda: [mons.get_item(i) for i in range(mons.get_n_items())]
        saved = _load_place()
        want = saved.get("output") or a.output
        mon = next((m for m in screens() if m.get_connector() == want), None) or \
            next((m for m in screens() if m.get_connector() == a.output), None) or (screens() or [None])[0]
        cur = {"mon": mon}

        def size():
            g = cur["mon"].get_geometry() if cur["mon"] else None
            return (g.width, g.height) if g else (1920, 1080)
        if layer:
            if mon is not None:
                LS.set_monitor(win, mon)
            # Placed by its top-left corner (layer-shell margins), so the grab bar can move it on its screen.
            LS.set_anchor(win, LS.Edge.TOP, True)
            LS.set_anchor(win, LS.Edge.LEFT, True)
        sw, sh = size()
        w = int(saved.get("w") or a.width)
        h = int(saved.get("h") or a.height or min(560, sh - 120))
        x = int(saved["x"]) if "x" in saved else (sw - w - 16 if a.edge == "right" else 16)
        y = int(saved["y"]) if "y" in saved else 60
        pos = {"x": x, "y": y, "w": w, "h": h}
        alpha = {"level": float(saved.get("alpha") or a.opacity)}

        def clamp():  # keep the whole box on its screen
            sw, sh = size()
            pos["x"] = max(0, min(pos["x"], sw - min(pos["w"], sw)))
            pos["y"] = max(0, min(pos["y"], sh - min(pos["h"], sh)))

        def move_to(m):
            """Put it on screen m at the same relative spot."""
            g0, g1 = cur["mon"].get_geometry(), m.get_geometry()
            fx = pos["x"] / max(1, g0.width - pos["w"]) if g0.width > pos["w"] else 0
            fy = pos["y"] / max(1, g0.height - pos["h"]) if g0.height > pos["h"] else 0
            cur["mon"] = m
            pos["x"], pos["y"] = int(fx * (g1.width - pos["w"])), int(fy * (g1.height - pos["h"]))
            clamp()
            LS.set_monitor(win, m)
            place()
            save()
            print(f"overlay: moved to {m.get_connector()} at {pos}", file=sys.stderr, flush=True)

        def hop(step):
            ms = sorted(screens(), key=lambda m: (m.get_geometry().x, m.get_geometry().y))
            if len(ms) > 1 and cur["mon"] in ms:
                move_to(ms[(ms.index(cur["mon"]) + step) % len(ms)])

        def place():
            if layer:
                LS.set_margin(win, LS.Edge.LEFT, pos["x"])
                LS.set_margin(win, LS.Edge.TOP, pos["y"])

        def save():
            _save_place({**pos, "output": cur["mon"].get_connector() if cur["mon"] else None, "alpha": alpha["level"]})
        if layer:
            clamp()
            place()
        win.set_default_size(w, h)

        # Transparency: see the game through it; fully opaque while the pointer is over it, so it's easy to read.
        def show_alpha(hover=False):
            win.set_opacity(1.0 if hover else max(0.25, min(1.0, alpha["level"])))
        hov = Gtk.EventControllerMotion()
        hov.connect("enter", lambda *_: show_alpha(True))
        hov.connect("leave", lambda *_: show_alpha(False))
        win.add_controller(hov)
        show_alpha()
        alpha_btn = Gtk.Button()

        def alpha_label():
            alpha_btn.set_label(f"◐ {round(alpha['level'] * 100)}%")

        def cycle_alpha(*_):
            i = min(range(len(ALPHAS)), key=lambda k: abs(ALPHAS[k] - alpha["level"]))
            alpha["level"] = ALPHAS[(i + 1) % len(ALPHAS)]
            alpha_label()
            save()
        alpha_label()
        alpha_btn.set_tooltip_text("Transparency when the pointer isn't over it (click to change)")
        alpha_btn.add_css_class("flat")
        alpha_btn.connect("clicked", cycle_alpha)

        view = WebKit.WebView()
        view.get_settings().set_enable_developer_extras(False)
        view.set_size_request(MIN_W, MIN_H - BAR) if not layer else view.set_size_request(w, h - BAR)
        view.set_vexpand(True)

        # Grab bar: drag to move; − / + to shrink or grow; × hides it (the shortcut or Pop out brings it back).
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        bar.set_size_request(-1, BAR)
        bar.add_css_class("hearthai-bar")
        grip = Gtk.Label(label="⠿  HearthAI")
        grip.set_hexpand(True)
        grip.set_xalign(0.0)
        bar.append(grip)

        def resize(step):
            sw, sh = size()
            pos["w"] = max(MIN_W, min(sw, pos["w"] + step * 40))
            pos["h"] = max(MIN_H, min(sh, pos["h"] + step * 60))
            view.set_size_request(pos["w"], pos["h"] - BAR)
            win.set_default_size(pos["w"], pos["h"])
            clamp()
            place()
            save()
        bar.append(alpha_btn)
        for text, tip, fn in (("◀", "Move to the screen on the left", lambda *_: hop(-1)),
                              ("▶", "Move to the screen on the right", lambda *_: hop(1)),
                              ("−", "Smaller", lambda *_: resize(-1)), ("+", "Bigger", lambda *_: resize(1)),
                              ("×", "Hide (the shortcut or Pop out shows it again)", lambda *_: win.set_visible(False))):
            b = Gtk.Button(label=text)
            b.set_tooltip_text(tip)
            b.add_css_class("flat")
            b.connect("clicked", fn)
            bar.append(b)

        drag = Gtk.GestureDrag()
        start = {}

        def drag_begin(*_):
            start.update(vx=pos["x"], vy=pos["y"], dx=0.0, dy=0.0, timer=0)

        def drag_update(_g, dx, dy):
            start["dx"], start["dy"] = dx, dy
            if not start.get("timer"):  # at most every 40 ms, so the compositor has applied the last move
                start["timer"] = GLib.timeout_add(40, apply_drag)

        def apply_drag():
            start["timer"] = 0
            # GTK measures the drag in the bar's own coordinates, and the bar moves with the window: the pointer's
            # real position is the reported offset plus where the window is now.
            start["vx"], start["vy"] = pos["x"] + start["dx"], pos["y"] + start["dy"]
            start["dx"] = start["dy"] = 0.0
            pos["x"], pos["y"] = int(start["vx"]), int(start["vy"])
            clamp()
            place()
            return False

        def drag_end(*_):
            if start.get("timer"):
                GLib.source_remove(start["timer"])
                apply_drag()
            # Let go past a screen's edge: hop to the screen the pointer went to (layer-shell windows belong to
            # one screen, so it moves when the drag ends).
            g = cur["mon"].get_geometry() if cur["mon"] else None
            print(f"overlay: drag ended on {cur['mon'].get_connector() if cur['mon'] else None}, pointer at "
                  f"{start.get('vx')}, {start.get('vy')} (box {pos})", file=sys.stderr, flush=True)
            if g is not None and start:
                px, py = g.x + start["vx"] + min(pos["w"], 120) / 2, g.y + start["vy"] + BAR / 2
                for m in screens():
                    mg = m.get_geometry()
                    # Side-by-side screens: match on x (a drag past the edge often ends a little above or below
                    # every screen), and on y only when screens are stacked.
                    stacked = any(o is not m and o.get_geometry().x == mg.x for o in screens())
                    if m is not cur["mon"] and mg.x <= px < mg.x + mg.width and \
                            (not stacked or mg.y <= py < mg.y + mg.height):
                        cur["mon"] = m
                        pos["x"], pos["y"] = int(g.x + start["vx"] - mg.x), int(g.y + start["vy"] - mg.y)
                        clamp()
                        LS.set_monitor(win, m)
                        place()
                        print(f"overlay: dropped onto {m.get_connector()}", file=sys.stderr, flush=True)
                        break
            save()

        drag.connect("drag-begin", drag_begin)
        drag.connect("drag-update", drag_update)
        drag.connect("drag-end", drag_end)
        grip.add_controller(drag)

        css = Gtk.CssProvider()
        rules = (".hearthai-bar { background: #1b1f27; color: #c9d1d9; padding: 0 4px; }"
                 ".hearthai-bar button { min-height: 0; min-width: 22px; padding: 0 4px; }")
        if hasattr(css, "load_from_string"):  # GTK 4.12+
            css.load_from_string(rules)
        else:
            css.load_from_data(rules.encode())
        Gtk.StyleContext.add_provider_for_display(win.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        def external(_view, action):  # "full panel" and other new-window links open in the normal browser
            uri = action.get_request().get_uri()
            if uri:
                Gio.AppInfo.launch_default_for_uri(uri, None)
            return None
        view.connect("create", external)

        # Keep the page alive: reload when a load fails (HearthAI restarting), the web process dies, or the page
        # isn't the mini panel any more (a reload that caught the server half-restarted left a blank full panel).
        def reload_later(*_):
            GLib.timeout_add_seconds(3, lambda: (view.load_uri(a.url), False)[1])
            return False
        view.connect("load-failed", lambda *_: reload_later() or True)
        view.connect("web-process-terminated", reload_later)

        def check():
            if not view.is_loading():
                def done(v, res):
                    try:
                        ok = v.evaluate_javascript_finish(res).to_boolean()
                    except GLib.Error:
                        ok = False
                    if not ok:
                        view.load_uri(a.url)
                view.evaluate_javascript("!!(document.body && document.body.classList.contains('mini') && typeof S === 'object')",
                                         -1, None, None, None, done)
            return True
        GLib.timeout_add_seconds(15, check)
        view.load_uri(a.url)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        if layer:
            box.append(bar)
        else:
            # A normal window: the window manager moves and resizes it like any other; we remember its size.
            hb = Gtk.HeaderBar()
            hb.set_title_widget(Gtk.Label(label="HearthAI"))
            bar.remove(alpha_btn)
            hb.pack_end(alpha_btn)
            win.set_titlebar(hb)

            def remember(*_):
                ww, wh = win.get_default_size()
                if ww > 0 and wh > 0:
                    pos["w"], pos["h"] = ww, wh
                    save()
                return False
            win.connect("close-request", remember)
            win.connect("notify::default-width", remember)
            win.connect("notify::default-height", remember)
        box.append(view)
        win.set_child(box)
        return win

    def activate(app):
        w = state["win"]
        if w is None:
            state["win"] = w = build(app)
            w.present()
        else:
            w.set_visible(not w.get_visible())  # a second launch toggles it

    app.connect("activate", activate)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
