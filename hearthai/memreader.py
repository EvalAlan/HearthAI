"""Read your card collection straight from the running Hearthstone process (read-only).

Hearthstone doesn't write the collection to its logs, so this follows the Mono runtime's own structures in
the game's memory. The Mono walker is a Python port of Scry 2's MIT-licensed reader
(github.com/ShawnMcCool/scry-2, native/scry2_collection_reader), first written for MTGAI; Hearthstone ships
the same Unity Mono runtime (MonoBleedingEdge/EmbedRuntime/mono-2.0-bdwgc.dll), so the offsets carry over:

  mono-2.0-bdwgc.dll export mono_get_root_domain -> MonoDomain -> assemblies -> images
  -> class "CollectionManager" -> static s_instance -> m_collectibleCards (List<CollectibleCard>)

Only process_vm_readv is used: nothing is written to the game and nothing is injected. Wine lets
same-user processes read its memory. If a Hearthstone update moves things, the read fails cleanly
and HearthAI keeps the last collection it read."""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import struct

# MonoOffsets::mtga_default() from Scry 2 (verified against Arena's mono-2.0-bdwgc.dll).
CLASS_FIELDS = 0x98
CLASS_RUNTIME_INFO = 0xD0
CLASS_DEF_FIELD_COUNT = 0x100
CLASS_VTABLE_SIZE = 0x5C
CLASS_NAME = 0x48
CLASS_PARENT = 0x30
CLASS_DEF_NEXT_CACHE = 0x108
CLASS_BLOB = 0x110
FIELD_SIZE = 32  # MonoClassField: type, name, parent, offset
DOMAIN_ID = 0x94
DOMAIN_ASSEMBLIES = 0xA0
RTI_DOMAIN_VTABLES = 0x08
VTABLE_SLOTS = 0x48
ASSEMBLY_NAME = 0x10
ASSEMBLY_IMAGE = 0x60
IMAGE_CLASS_CACHE = 0x4D0
HASH_SIZE = 0x18
HASH_TABLE = 0x20
ARRAY_LEN = 0x18
ARRAY_DATA = 0x20
FIELD_ATTR_STATIC = 0x10
MAX_ENTRIES = 200_000


class ReadError(Exception):
    pass


class _IOVec(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("len", ctypes.c_size_t)]


_libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
_libc.process_vm_readv.argtypes = [ctypes.c_int, ctypes.POINTER(_IOVec), ctypes.c_ulong,
                                   ctypes.POINTER(_IOVec), ctypes.c_ulong, ctypes.c_ulong]
_libc.process_vm_readv.restype = ctypes.c_ssize_t


def find_pid() -> int | None:
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/comm") as fh:
                if fh.read().strip() == "Hearthstone.exe":
                    return int(d)
        except OSError:
            continue
    return None


class Mem:
    def __init__(self, pid: int):
        self.pid = pid

    def read(self, addr: int, n: int) -> bytes:
        if not addr or n <= 0:
            raise ReadError(f"bad read {addr:#x}+{n}")
        buf = ctypes.create_string_buffer(n)
        local = _IOVec(ctypes.cast(buf, ctypes.c_void_p), n)
        remote = _IOVec(ctypes.c_void_p(addr), n)
        got = _libc.process_vm_readv(self.pid, ctypes.byref(local), 1, ctypes.byref(remote), 1, 0)
        if got != n:
            raise ReadError(f"read {addr:#x}+{n} failed (errno {ctypes.get_errno()})")
        return buf.raw

    def u64(self, addr): return struct.unpack("<Q", self.read(addr, 8))[0]
    def i32(self, addr): return struct.unpack("<i", self.read(addr, 4))[0]
    def u32(self, addr): return struct.unpack("<I", self.read(addr, 4))[0]
    def u16(self, addr): return struct.unpack("<H", self.read(addr, 2))[0]

    def cstr(self, addr, n=256) -> str:
        if not addr:
            return ""
        try:
            b = self.read(addr, n)
        except ReadError:
            b = self.read(addr, 64)
        return b.split(b"\0", 1)[0].decode("utf-8", "replace")


def mono_base(pid: int) -> int | None:
    with open(f"/proc/{pid}/maps") as fh:
        starts = [int(line.split("-", 1)[0], 16) for line in fh if "mono-2.0-bdwgc.dll" in line.lower()]
    return min(starts) if starts else None


def export_rva(m: Mem, base: int, symbol: str) -> int | None:
    """Look up an exported function in a PE32+ image mapped at base."""
    pe = m.i32(base + 0x3C)
    if m.read(base + pe, 4) != b"PE\0\0":
        return None
    opt = base + pe + 24
    if m.u16(opt) != 0x20B:  # PE32+
        return None
    exp_rva, exp_size = struct.unpack("<II", m.read(opt + 112, 8))
    if not exp_rva:
        return None
    d = m.read(base + exp_rva, 40)
    n_names, funcs, names, ords = struct.unpack("<I", d[24:28])[0], *struct.unpack("<III", d[28:40])
    target = symbol.encode()
    name_ptrs = struct.unpack(f"<{n_names}I", m.read(base + names, 4 * n_names))
    for i, rva in enumerate(name_ptrs):
        if m.read(base + rva, len(target) + 1) == target + b"\0":
            ordinal = struct.unpack("<H", m.read(base + ords + 2 * i, 2))[0]
            return struct.unpack("<I", m.read(base + funcs + 4 * ordinal, 4))[0]
    return None


class Walker:
    def __init__(self, m: Mem):
        self.m = m

    def root_domain(self, base: int) -> int:
        rva = export_rva(self.m, base, "mono_get_root_domain")
        if rva is None:
            raise ReadError("mono_get_root_domain not exported")
        fn = base + rva
        body = self.m.read(fn, 8)
        if body[:3] != b"\x48\x8b\x05" or body[7] != 0xC3:  # mov rax, [rip+disp32]; ret
            raise ReadError("unexpected mono_get_root_domain prologue")
        disp = struct.unpack("<i", body[3:7])[0]
        dom = self.m.u64(fn + 7 + disp)
        if not dom:
            raise ReadError("root domain not initialised yet")
        return dom

    def images(self, domain: int):
        node = self.m.u64(domain + DOMAIN_ASSEMBLIES)
        for _ in range(1000):
            if not node:
                return
            asm, nxt = struct.unpack("<QQ", self.m.read(node, 16))
            if asm:
                img = self.m.u64(asm + ASSEMBLY_IMAGE)
                if img:
                    yield self.m.cstr(self.m.u64(asm + ASSEMBLY_NAME)), img
            node = nxt

    def find_class(self, images, name: str) -> int | None:
        for _, img in images:
            cache = img + IMAGE_CLASS_CACHE
            size = self.m.i32(cache + HASH_SIZE)
            table = self.m.u64(cache + HASH_TABLE)
            if not 0 < size < 1 << 20 or not table:
                continue
            heads = struct.unpack(f"<{size}Q", self.m.read(table, 8 * size))
            for node in heads:
                hops = 0
                while node and hops < 10000:
                    hops += 1
                    if self.m.cstr(self.m.u64(node + CLASS_NAME), 128) == name:
                        return node
                    node = self.m.u64(node + CLASS_DEF_NEXT_CACHE)
        return None

    def field(self, klass: int, name: str, chain: bool = False):
        """(offset, is_static) of a field, also matching C# auto-property backing fields."""
        trimmed = name.lstrip("_")
        backing = f"<{trimmed[:1].upper()}{trimmed[1:]}>k__BackingField" if trimmed else None
        for _ in range(7 if chain else 1):
            if not klass:
                return None
            blob = self.m.read(klass, CLASS_BLOB)
            fields = struct.unpack_from("<Q", blob, CLASS_FIELDS)[0]
            count = struct.unpack_from("<I", blob, CLASS_DEF_FIELD_COUNT)[0]
            hit = None
            if fields and count < 5000:
                raw = self.m.read(fields, FIELD_SIZE * count) if count else b""
                for i in range(count):
                    ftype, fname, _, foff = struct.unpack_from("<QQQi", raw, i * FIELD_SIZE)
                    nm = self.m.cstr(fname, 128) if fname else ""
                    if nm == name or nm == backing:
                        attrs = self.m.u32(ftype + 8) if ftype else 0
                        res = (foff, bool(attrs & FIELD_ATTR_STATIC))
                        if nm == name:
                            return res
                        hit = hit or res
            if hit:
                return hit
            klass = struct.unpack_from("<Q", blob, CLASS_PARENT)[0]
        return None

    def obj_class(self, obj: int) -> int:
        return self.m.u64(self.m.u64(obj))  # object -> MonoVTable -> MonoClass

    def ptr_field(self, obj: int, name: str, chain: bool = True) -> int:
        f = self.field(self.obj_class(obj), name, chain)
        if not f or f[1] or f[0] < 0:
            raise ReadError(f"field {name} not found")
        p = self.m.u64(obj + f[0])
        if not p:
            raise ReadError(f"field {name} is null")
        return p

    def static_ptr(self, klass: int, domain: int, name: str) -> int:
        f = self.field(klass, name)
        if not f or not f[1]:
            raise ReadError(f"static {name} not found")
        rti = self.m.u64(klass + CLASS_RUNTIME_INFO)
        did = self.m.i32(domain + DOMAIN_ID)
        if not rti or did < 0 or did > self.m.u16(rti):
            raise ReadError("class not initialised in this domain")
        vt = self.m.u64(rti + RTI_DOMAIN_VTABLES + 8 * did)
        size = self.m.i32(klass + CLASS_VTABLE_SIZE)
        storage = self.m.u64(vt + VTABLE_SLOTS + 8 * size)
        p = self.m.u64(storage + f[0])
        if not p:
            raise ReadError(f"{name} is null (still loading?)")
        return p

    def int_int_dict(self, d: int, dict_class: int) -> dict[int, int]:
        entries_f = self.field(dict_class, "_entries")
        count_f = self.field(dict_class, "_count")
        if not entries_f or not count_f:
            raise ReadError("Dictionary layout not recognised")
        arr = self.m.u64(d + entries_f[0])
        count = self.m.i32(d + count_f[0])
        cap = self.m.u64(arr + ARRAY_LEN)
        n = min(max(count, 0), cap, MAX_ENTRIES)
        raw = self.m.read(arr + ARRAY_DATA, 16 * n) if n else b""
        out = {}
        for i in range(n):
            h, _, key, val = struct.unpack_from("<iiii", raw, 16 * i)
            if h == (key & 0x7FFFFFFF) and val > 0:  # used slots only
                out[key] = val
        return out




def _list(w: Walker, lst: int) -> list[int]:
    """Element pointers of a System.Collections.Generic.List<T> of reference types."""
    items_f, size_f = w.field(w.obj_class(lst), "_items"), w.field(w.obj_class(lst), "_size")
    items = w.m.u64(lst + (items_f[0] if items_f else 0x10))
    size = w.m.i32(lst + (size_f[0] if size_f else 0x18))
    if not 0 <= size <= MAX_ENTRIES or w.m.u64(items + ARRAY_LEN) < size:
        raise ReadError("list layout not recognised")
    return list(struct.unpack(f"<{size}Q", w.m.read(items + ARRAY_DATA, 8 * size))) if size else []


def read_collection(pid: int | None = None) -> dict:
    """Your Hearthstone collection: {"cards": {dbfId: {"normal": n, "golden": n, "signature": n, "diamond": n}}}.

    Path: CollectionManager.s_instance.m_collectibleCards, a List<CollectibleCard>; each has m_CardDbId,
    m_PremiumType (0 normal, 1 golden, 2 diamond, 3 signature) and <OwnedCount>k__BackingField.
    Raises ReadError with a reason when it can't."""
    pid = pid or find_pid()
    if not pid:
        raise ReadError("Hearthstone isn't running")
    base = mono_base(pid)
    if not base:
        raise ReadError("Mono runtime not loaded yet")
    w = Walker(Mem(pid))
    try:
        dom = w.root_domain(base)
        imgs = list(w.images(dom))
        cm = w.find_class(imgs, "CollectionManager")
        if not cm:
            raise ReadError("Hearthstone classes not found (still starting?)")
        inst = w.static_ptr(cm, dom, "s_instance")
        loaded = w.field(cm, "m_collectionLoaded")
        if loaded and not w.m.read(inst + loaded[0], 1)[0]:
            raise ReadError("collection not loaded yet (log in first)")
        els = _list(w, w.ptr_field(inst, "m_collectibleCards"))
        if not els:
            raise ReadError("collection is empty (not logged in yet?)")
        k = w.obj_class(els[0])
        offs = {}
        for nm in ("m_CardDbId", "m_PremiumType", "OwnedCount"):
            f = w.field(k, nm)
            if not f or f[1]:
                raise ReadError(f"CollectibleCard.{nm} not found")
            offs[nm] = f[0]
        span = max(offs.values()) + 4
        kinds = {0: "normal", 1: "golden", 2: "diamond", 3: "signature"}
        cards: dict[int, dict] = {}
        for el in els:
            if not el:
                continue
            raw = w.m.read(el, span)
            n = struct.unpack_from("<i", raw, offs["OwnedCount"])[0]
            if n <= 0:
                continue
            dbf = struct.unpack_from("<i", raw, offs["m_CardDbId"])[0]
            prem = struct.unpack_from("<i", raw, offs["m_PremiumType"])[0]
            c = cards.setdefault(dbf, {})
            key = kinds.get(prem, "normal")
            c[key] = c.get(key, 0) + n
    except (ReadError, struct.error, OSError) as e:
        raise ReadError(str(e)) from None
    return {"cards": cards, "pid": pid}


if __name__ == "__main__":
    import time
    t = time.time()
    c = read_collection()
    print(f"{len(c['cards'])} unique cards, {sum(sum(v.values()) for v in c['cards'].values())} copies in {time.time() - t:.2f}s")


# ---- generic object navigation (account data: currencies, packs, reward track, quests) -------------
class Obj:
    """A managed object in the game's memory, read by field name."""

    def __init__(self, w: Walker, addr: int):
        if not addr:
            raise ReadError("null object")
        self.w, self.addr = w, addr

    @property
    def cls(self) -> str:
        return self.w.m.cstr(self.w.m.u64(self.w.obj_class(self.addr) + CLASS_NAME), 128)

    def _off(self, name: str) -> int:
        f = self.w.field(self.w.obj_class(self.addr), name, True)
        if not f or f[1] or f[0] < 0:
            raise ReadError(f"{self.cls}.{name} not found")
        return f[0]

    def ptr(self, name: str) -> int:
        return self.w.m.u64(self.addr + self._off(name))

    def obj(self, name: str) -> "Obj":
        return Obj(self.w, self.ptr(name))

    def i32(self, name: str) -> int:
        return self.w.m.i32(self.addr + self._off(name))

    def i64(self, name: str) -> int:
        return struct.unpack("<q", self.w.m.read(self.addr + self._off(name), 8))[0]

    def bool(self, name: str) -> bool:
        return bool(self.w.m.read(self.addr + self._off(name), 1)[0])

    def str(self, name: str) -> str:
        return read_string(self.w, self.ptr(name))


def read_string(w: Walker, p: int) -> str:
    """System.String: length at +0x10, UTF-16 at +0x14."""
    if not p:
        return ""
    n = w.m.i32(p + 0x10)
    if not 0 <= n <= 4096:
        return ""
    return w.m.read(p + 0x14, 2 * n).decode("utf-16le", "replace") if n else ""


def loc_string(w: Walker, p: int) -> str:
    """A DbfLocValue (localized text in a game data record): its current-locale string."""
    if not p:
        return ""
    try:
        return Obj(w, p).str("m_currentLocaleValue")
    except ReadError:
        return ""


def list_items(w: Walker, lst: int) -> list[int]:
    return _list(w, lst) if lst else []


def map_items(w: Walker, m: int, key_size: int = 8, val_size: int = 8) -> list[tuple[bytes, bytes]]:
    """Entries of Hearthstone's Map<K,V> (a copy of Mono's old Dictionary: keySlots/valueSlots/linkSlots,
    a slot is used when its link's HashCode has the high bit set). Returns raw (key, value) bytes."""
    # Generic instances carry no field definitions; these are Map`2's own offsets.
    links, keys, vals = struct.unpack("<QQQ", w.m.read(m + 24, 24))
    touched = w.m.i32(m + 56)
    n = min(touched, w.m.u64(keys + ARRAY_LEN), MAX_ENTRIES)
    if n <= 0:
        return []
    kr = w.m.read(keys + ARRAY_DATA, key_size * n)
    vr = w.m.read(vals + ARRAY_DATA, val_size * n)
    lr = w.m.read(links + ARRAY_DATA, 8 * n)
    out = []
    for i in range(n):
        h = struct.unpack_from("<I", lr, 8 * i)[0]
        if h & 0x80000000:
            out.append((kr[key_size * i:key_size * (i + 1)], vr[val_size * i:val_size * (i + 1)]))
    return out


def dict_items(w: Walker, d: int) -> list[tuple[int, int]]:
    """(key as int, value pointer) of a Dictionary<K, V> with 24-byte entries: hashCode, next, key (4 or 8
    bytes, padded), reference value."""
    ent = w.m.u64(d + 0x18)
    n = min(w.m.u64(ent + ARRAY_LEN), MAX_ENTRIES) if ent else 0
    raw = w.m.read(ent + ARRAY_DATA, 24 * n) if n else b""
    out = []
    for i in range(n):
        h, _, k, v = struct.unpack_from("<iiqQ", raw, 24 * i)
        if h >= 0 and v:
            out.append((k & 0xFFFFFFFF if k >> 32 == 0 else k, v))
    return out


def dict_obj_values(w: Walker, d: int) -> list[int]:
    """Values of a System.Collections.Generic.Dictionary<K, V> whose entries are 24 bytes (an 8-byte key
    or a 4-byte key padded, and a reference value): hashCode, next, key, value."""
    ent = w.m.u64(d + 0x18)  # Dictionary<K,V>._entries (generic instances carry no field definitions)
    n = min(w.m.u64(ent + ARRAY_LEN), MAX_ENTRIES)
    raw = w.m.read(ent + ARRAY_DATA, 24 * n) if n else b""
    out = []
    for i in range(n):
        h, _, _, v = struct.unpack_from("<iiQQ", raw, 24 * i)
        if h >= 0 and v:
            out.append(v)
    return out


class Session:
    """One connection to the running game: the Mono walker plus its services by class name."""

    def __init__(self, pid: int | None = None):
        pid = pid or find_pid()
        if not pid:
            raise ReadError("Hearthstone isn't running")
        base = mono_base(pid)
        if not base:
            raise ReadError("Mono runtime not loaded yet")
        self.pid = pid
        self.w = Walker(Mem(pid))
        self.dom = self.w.root_domain(base)
        self.imgs = list(self.w.images(self.dom))
        self._services: dict[str, int] | None = None

    def services(self) -> dict[str, int]:
        if self._services is None:
            sm = self.w.find_class(self.imgs, "ServiceManager")
            if not sm:
                raise ReadError("ServiceManager not found")
            loc = Obj(self.w, self.w.static_ptr(sm, self.dom, "s_runtimeServices"))
            out = {}
            for info in dict_obj_values(self.w, loc.ptr("m_services")):
                try:
                    svc = Obj(self.w, info).ptr("Service")
                    if svc:
                        out[Obj(self.w, svc).cls] = svc
                except ReadError:
                    continue
            self._services = out
        return self._services

    def service(self, name: str) -> Obj:
        p = self.services().get(name)
        if not p:
            raise ReadError(f"service {name} not running")
        return Obj(self.w, p)
