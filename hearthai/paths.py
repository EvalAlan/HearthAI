"""Where Hearthstone's files live: Battle.net inside a Steam (Proton) or Wine prefix, or a native install."""
from __future__ import annotations

import glob
import os
import re
from pathlib import Path

CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "hearthai"
STATE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "hearthai"
DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "hearthai"
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "hearthai" / "config.json"

GAME_DIRS = ("Program Files (x86)/Hearthstone", "Program Files/Hearthstone")

# What HearthAI needs Hearthstone to log. Power must be verbose (it carries every entity's tags). Not Zone: nothing
# reads it, and it grows fastest.
LOG_SECTIONS = ("Power", "LoadingScreen", "Arena", "Decks", "Achievements", "FullScreenFX", "Gameplay", "Net")
# Hearthstone stops writing every log once one file reaches its size limit (10 MB by default), which a long session
# of verbose Power logging reaches in under an hour. -1 turns the limit off (the setting deck trackers use).
LOG_LIMIT = "[Log]\nFileSizeLimit.Int=-1\n"
LOG_FULL_BYTES = 10_000_000


def steam_libraries() -> list[Path]:
    roots = [Path.home() / p for p in (
        ".local/share/Steam", ".steam/steam", ".steam/root",
        ".var/app/com.valvesoftware.Steam/.local/share/Steam")]
    libs: list[Path] = []
    for root in roots:
        vdf = root / "steamapps/libraryfolders.vdf"
        if vdf.is_file():
            for m in re.finditer(r'"path"\s+"([^"]+)"', vdf.read_text(errors="replace")):
                libs.append(Path(m.group(1).replace("\\\\", "\\")))
        if (root / "steamapps").is_dir():
            libs.append(root)
    seen, out = set(), []
    for lib in libs:
        key = os.path.realpath(lib)
        if key not in seen:
            seen.add(key)
            out.append(lib)
    return out


def prefixes() -> list[Path]:
    """Every Wine drive_c that might hold Battle.net: Steam's compatdata (Battle.net added as a non-Steam
    game gets its own prefix), Lutris/Bottles-style ~/Games prefixes and ~/.wine."""
    out: list[Path] = []
    for lib in steam_libraries():
        out += [Path(p) for p in glob.glob(str(lib / "steamapps/compatdata/*/pfx/drive_c"))]
    out += [Path(p) for p in glob.glob(str(Path.home() / "Games/*/drive_c"))]
    out += [Path(p) for p in glob.glob(str(Path.home() / ".var/app/com.usebottles.bottles/data/bottles/bottles/*/drive_c"))]
    if (Path.home() / ".wine/drive_c").is_dir():
        out.append(Path.home() / ".wine/drive_c")
    return out


def find_game_dir() -> Path | None:
    env = os.environ.get("HEARTHSTONE_DIR")
    if env:
        return Path(env)
    found = []
    for pfx in prefixes():
        for rel in GAME_DIRS:
            d = pfx / rel
            if (d / "Hearthstone.exe").is_file():
                found.append(d)
    for d in ("C:/Program Files (x86)/Hearthstone", "/Applications/Hearthstone"):
        if Path(d).is_dir():
            found.append(Path(d))
    if not found:
        return None
    # Several prefixes: the one played most recently.
    return max(found, key=lambda d: _mtime(d / "Logs"))


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def find_log_config(game_dir: Path | None = None) -> Path | None:
    """%LOCALAPPDATA%/Blizzard/Hearthstone/log.config of the prefix the game lives in."""
    game_dir = game_dir or find_game_dir()
    if game_dir is None:
        return None
    drive_c = next((p for p in game_dir.parents if p.name == "drive_c"), None)
    if drive_c is None:
        local = os.environ.get("LOCALAPPDATA")
        return Path(local) / "Blizzard/Hearthstone/log.config" if local else None
    users = sorted(glob.glob(str(drive_c / "users/*/AppData/Local/Blizzard/Hearthstone")))
    users = [u for u in users if "/Public/" not in u]
    if users:
        return Path(users[0]) / "log.config"
    for u in glob.glob(str(drive_c / "users/*")):
        if not u.endswith("/Public"):
            return Path(u) / "AppData/Local/Blizzard/Hearthstone/log.config"
    return None


def log_sessions(game_dir: Path | None = None) -> list[Path]:
    """Hearthstone writes each run's logs to Logs/Hearthstone_YYYY_MM_DD_HH_MM_SS/ (oldest first).
    Older clients wrote straight into Logs/."""
    env = os.environ.get("HEARTHSTONE_LOGS")
    if env:
        return [Path(env)]
    game_dir = game_dir or find_game_dir()
    if game_dir is None:
        return []
    logs = game_dir / "Logs"
    sessions = sorted(Path(p) for p in glob.glob(str(logs / "Hearthstone_*")) if Path(p).is_dir())
    if not sessions and (logs / "Power.log").is_file():
        sessions = [logs]
    return sessions


def current_log_dir(game_dir: Path | None = None) -> Path | None:
    s = log_sessions(game_dir)
    return s[-1] if s else None


def log_config_text() -> str:
    parts = [LOG_LIMIT]
    for s in LOG_SECTIONS:
        parts.append(f"[{s}]\nLogLevel=1\nFilePrinting=true\nConsolePrinting=false\nScreenPrinting=false\n"
                     f"Verbose={'true' if s == 'Power' else 'false'}\n")
    return "\n".join(parts)


def log_config_ok(path: Path | None) -> bool:
    """True if log.config turns on file logging for every section HearthAI reads, with Power verbose."""
    if path is None or not path.is_file():
        return False
    text = path.read_text(errors="replace")
    sections: dict[str, dict[str, str]] = {}
    cur = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            cur = sections.setdefault(line[1:-1], {})
        elif "=" in line and cur is not None:
            k, v = line.split("=", 1)
            cur[k.strip().lower()] = v.strip().lower()
    for s in ("Power", "Decks", "LoadingScreen"):
        sec = sections.get(s)
        if not sec or sec.get("fileprinting") != "true":
            return False
    if (sections.get("Log") or {}).get("filesizelimit.int") != "-1":
        return False
    return sections["Power"].get("verbose") == "true"


def ensure_log_config(path: Path | None) -> bool:
    """Write log.config if it is missing or incomplete. Returns True if it changed (the game must restart)."""
    if path is None or log_config_ok(path):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        path.with_suffix(".config.bak").write_text(path.read_text(errors="replace"))
    path.write_text(log_config_text())
    return True
