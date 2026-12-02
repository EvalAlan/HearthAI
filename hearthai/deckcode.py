"""Hearthstone deck codes (the AAE... strings): base64 of varints.

    0, version 1, format (1 Wild, 2 Standard, 3 Classic, 4 Twist),
    heroes: n, dbfIds; cards x1: n, dbfIds; x2: n, dbfIds; xN: n, (dbfId, count) pairs,
    then optionally a sideboard section (1, then the same three lists with each card's owner dbfId).
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field

FORMATS = {1: "Wild", 2: "Standard", 3: "Classic", 4: "Twist"}


@dataclass
class Deck:
    format: int = 2
    heroes: list[int] = field(default_factory=list)
    cards: dict[int, int] = field(default_factory=dict)       # dbfId -> copies
    sideboard: dict[tuple[int, int], int] = field(default_factory=dict)  # (dbfId, owner dbfId) -> copies
    name: str = ""
    deck_id: int | None = None

    @property
    def size(self) -> int:
        return sum(self.cards.values())


def _read_varint(data: bytes, i: int) -> tuple[int, int]:
    shift = val = 0
    while True:
        if i >= len(data):
            raise ValueError("deck code ends mid-number")
        b = data[i]
        i += 1
        val |= (b & 0x7F) << shift
        if not b & 0x80:
            return val, i
        shift += 7


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def decode(code: str) -> Deck:
    code = code.strip()
    data = base64.b64decode(code + "=" * (-len(code) % 4))
    i = 0
    if not data or data[0] != 0:
        raise ValueError("not a Hearthstone deck code")
    i = 1
    version, i = _read_varint(data, i)
    if version != 1:
        raise ValueError(f"unsupported deck code version {version}")
    fmt, i = _read_varint(data, i)
    d = Deck(format=fmt)
    n, i = _read_varint(data, i)
    for _ in range(n):
        h, i = _read_varint(data, i)
        d.heroes.append(h)
    for copies in (1, 2):
        n, i = _read_varint(data, i)
        for _ in range(n):
            c, i = _read_varint(data, i)
            d.cards[c] = d.cards.get(c, 0) + copies
    n, i = _read_varint(data, i)
    for _ in range(n):
        c, i = _read_varint(data, i)
        k, i = _read_varint(data, i)
        d.cards[c] = d.cards.get(c, 0) + k
    if i < len(data):
        has_sb, i = _read_varint(data, i)
        if has_sb == 1:
            for copies in (1, 2):
                n, i = _read_varint(data, i)
                for _ in range(n):
                    c, i = _read_varint(data, i)
                    owner, i = _read_varint(data, i)
                    d.sideboard[(c, owner)] = copies
            n, i = _read_varint(data, i)
            for _ in range(n):
                c, i = _read_varint(data, i)
                k, i = _read_varint(data, i)
                owner, i = _read_varint(data, i)
                d.sideboard[(c, owner)] = k
    return d


def encode(d: Deck) -> str:
    out = bytearray([0])
    out += _varint(1) + _varint(d.format)
    out += _varint(len(d.heroes)) + b"".join(_varint(h) for h in d.heroes)
    ones = sorted(c for c, k in d.cards.items() if k == 1)
    twos = sorted(c for c, k in d.cards.items() if k == 2)
    many = sorted((c, k) for c, k in d.cards.items() if k > 2)
    out += _varint(len(ones)) + b"".join(_varint(c) for c in ones)
    out += _varint(len(twos)) + b"".join(_varint(c) for c in twos)
    out += _varint(len(many)) + b"".join(_varint(c) + _varint(k) for c, k in many)
    if d.sideboard:
        out += _varint(1)
        sb1 = sorted((c, o) for (c, o), k in d.sideboard.items() if k == 1)
        sb2 = sorted((c, o) for (c, o), k in d.sideboard.items() if k == 2)
        sbn = sorted((c, o, k) for (c, o), k in d.sideboard.items() if k > 2)
        out += _varint(len(sb1)) + b"".join(_varint(c) + _varint(o) for c, o in sb1)
        out += _varint(len(sb2)) + b"".join(_varint(c) + _varint(o) for c, o in sb2)
        out += _varint(len(sbn)) + b"".join(_varint(c) + _varint(k) + _varint(o) for c, o, k in sbn)
    else:
        out += _varint(0)
    return base64.b64encode(bytes(out)).decode()
