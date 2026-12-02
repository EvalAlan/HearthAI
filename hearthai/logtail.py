"""Follow Hearthstone's log files as they grow.

Each Hearthstone run writes its logs to a new Logs/Hearthstone_<date>/ folder, so the follower also
watches for a newer folder and moves to it (calling on_reset). Within a run, a file that shrinks or is
replaced is read again from the start."""
from __future__ import annotations

import os
from pathlib import Path


class LineTailer:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.fh = None
        self.inode = None
        self.pos = 0
        self.partial = ""

    def _open(self) -> bool:
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return False
        if self.fh is not None and st.st_ino == self.inode and st.st_size >= self.pos:
            return True
        if self.fh is not None:
            self.fh.close()
        self.fh = open(self.path, "rb")
        self.inode, self.pos, self.partial = st.st_ino, 0, ""
        return True

    def read(self, max_bytes: int = 8 * 1024 * 1024) -> list[str]:
        """Complete new lines since the last call."""
        if not self._open():
            return []
        self.fh.seek(self.pos)
        data = self.fh.read(max_bytes)
        if not data:
            return []
        self.pos += len(data)
        text = self.partial + data.decode("utf-8", errors="replace")
        lines = text.split("\n")
        self.partial = lines.pop()
        return lines

    def at_end(self) -> bool:
        try:
            return self.pos >= os.stat(self.path).st_size
        except FileNotFoundError:
            return True

    def close(self) -> None:
        if self.fh is not None:
            self.fh.close()
            self.fh = None


class SessionFollower:
    """Follows several log files (Power.log, Decks.log, ...) in the newest session folder."""

    def __init__(self, find_dir, names: tuple[str, ...] = ("Power.log", "Decks.log", "LoadingScreen.log"),
                 on_reset=None):
        self.find_dir = find_dir
        self.names = names
        self.on_reset = on_reset
        self.dir: Path | None = None
        self.tailers: dict[str, LineTailer] = {}

    def _check_dir(self) -> None:
        d = self.find_dir()
        if d is not None and d != self.dir:
            for t in self.tailers.values():
                t.close()
            first = self.dir is None
            self.dir = d
            self.tailers = {n: LineTailer(d / n) for n in self.names}
            if not first and self.on_reset:
                self.on_reset(d)

    def read(self) -> dict[str, list[str]]:
        self._check_dir()
        return {n: t.read() for n, t in self.tailers.items()}

    def at_end(self) -> bool:
        return all(t.at_end() for t in self.tailers.values())
