"""Decks.log: your saved decks ("Deck Contents Received:") and the deck you queue with
("Finding Game With Deck:", "Starting Practice Game With Deck:", ...). Each block is
    ### <deck name>
    # Deck ID: <id>
    <deck code>
"""
from __future__ import annotations

import logging
import re

from . import deckcode

log = logging.getLogger("hearthai.decks")
LINE = re.compile(r"^[DIWE] \d\d:\d\d:\d\d(?:\.\d+)? (.*)$")


class DecksParser:
    def __init__(self, on_deck_list=None, on_queue=None):
        self.on_deck_list = on_deck_list or (lambda decks: None)
        self.on_queue = on_queue or (lambda deck, how: None)
        self.mode: str | None = None   # "list" or the "Finding Game" text
        self.cur: dict = {}
        self.listing: list[dict] = []
        self.decks: dict[int, dict] = {}
        self.queued: dict | None = None

    def feed(self, line: str) -> None:
        m = LINE.match(line.rstrip("\r\n"))
        if not m:
            return
        s = m.group(1).strip()
        try:
            self._line(s)
        except Exception:
            log.exception("Decks.log line failed: %s", s[:200])

    def _line(self, s: str) -> None:
        if s == "Deck Contents Received:":
            self._flush_list()
            self.mode, self.cur, self.listing = "list", {}, []
            return
        if s.endswith("With Deck:"):
            self._flush_list()
            self.mode, self.cur = s[:-len(" With Deck:")], {}
            return
        if self.mode is None:
            return
        if s.startswith("### "):
            self.cur = {"name": s[4:].strip()}
        elif s.startswith("# Deck ID:"):
            try:
                self.cur["deck_id"] = int(s.split(":", 1)[1])
            except ValueError:
                pass
        elif s.startswith("AAE") and self.cur:
            self.cur["code"] = s
            try:
                d = deckcode.decode(s)
                self.cur["format"] = deckcode.FORMATS.get(d.format, str(d.format))
            except Exception:
                pass
            if self.mode == "list":
                self.listing.append(self.cur)
                if self.cur.get("deck_id") is not None:
                    self.decks[self.cur["deck_id"]] = self.cur
            else:
                self.queued = self.cur
                self.on_queue(self.cur, self.mode)
                self.mode = None
            self.cur = {}
        elif not s.startswith("#"):
            self._flush_list()
            self.mode = None

    def _flush_list(self) -> None:
        if self.mode == "list" and self.listing:
            self.on_deck_list(list(self.listing))
            self.listing = []
