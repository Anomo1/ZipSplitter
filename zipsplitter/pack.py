"""Planning and writing a set of zips that never exceed the size limit.

Files are compressed on every core first, so each one is placed by its real
compressed size and not by a guess. One thread writes. A file larger than the
limit is cut into numbered parts (film.mp4.001, .002, ...).

The zip container is written here because `zipfile` cannot append data that was
already compressed elsewhere. The result is a plain zip any program can open.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import struct
import threading
import time
import zlib
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import cache
from typing import BinaryIO

from .files import (
    Cancelled,
    Item,
    Scan,
    ZipSplitterError,
    describe_error,
    format_size,
    is_inside,
    long_path,
    move_into_place,
)
from .sources import NEEDS_BSDTAR, archive_ending, scan_sources, unpack

ORDERS = {
    "Fewest zips": None,
    "Name": lambda item: item.name.lower(),
    "Date": lambda item: item.mtime,
    "Type": lambda item: (item.extension, item.name.lower()),
}
MIN_LIMIT = 1_000_000
JOIN_NOTE = " - how to join.txt"

STORED, DEFLATED = 0, 8
SMALL = 1 << 18  # files up to this size are read and compressed in one go
BLOCK = {DEFLATED: 1 << 20, STORED: 1 << 22}
SAMPLE = 1 << 16
OPEN_BOXES = 64  # zips that may still receive files, so also the open file handles
FLAG_UTF8 = 0x800
BIG = 0xFFFFFFFF
DEFLATE_END = b"\x03\x00"  # an empty final block
ALREADY_PACKED = frozenset(
    ".jpg .jpeg .png .gif .webp .heic .heif .avif .mp4 .mkv .mov .avi .webm .m4v .wmv .flv .mp3 .m4a "
    ".aac .ogg .opus .flac .wma .zip .7z .rar .gz .xz .bz2 .zst .jar .apk .docx .xlsx .pptx .epub".split()
)


# --- CRC of a whole file from the CRCs of its blocks, which are read in parallel ---


def _gf2_times(matrix: tuple[int, ...], vector: int) -> int:
    result = 0
    for row in matrix:
        if vector & 1:
            result ^= row
        vector >>= 1
    return result


@cache
def _zeros(exponent: int) -> tuple[int, ...]:
    """Matrix that advances a CRC-32 over 2**exponent zero bytes."""
    if exponent:
        half = _zeros(exponent - 1)
    else:
        half = (0xEDB88320, *(1 << n for n in range(31)))  # one zero bit
        for _ in range(2):
            half = tuple(_gf2_times(half, row) for row in half)
    return tuple(_gf2_times(half, row) for row in half)


def combine_crc(first: int, second: int, second_length: int) -> int:
    exponent = 0
    while second_length:
        if second_length & 1:
            first = _gf2_times(_zeros(exponent), first)
        second_length >>= 1
        exponent += 1
    return first ^ second


# --- The zip container ---


@dataclass(slots=True)
class Entry:
    name: bytes
    item: Item
    method: int
    offset: int
    padded: int = 0  # bytes kept free so the name can still grow into a part name
    crc: int = 0
    raw: int = 0
    packed: int = 0
    comment: bytes = b""

    @property
    def _stamp(self) -> bytes:
        try:
            t = time.localtime(self.item.mtime)
        except (OSError, OverflowError, ValueError):
            t = time.localtime(0)
        if not 1980 <= t.tm_year <= 2107:  # all a zip can hold
            return struct.pack("<HH", 0, 0x21)
        date = (t.tm_year - 1980) << 9 | t.tm_mon << 5 | t.tm_mday
        return struct.pack("<HH", t.tm_hour << 11 | t.tm_min << 5 | min(t.tm_sec, 59) // 2, date)

    def _core(self, version: int, raw: int, packed: int, extra: bytes) -> bytes:
        flags = 0 if self.name.isascii() else FLAG_UTF8
        return (
            struct.pack("<HHH", version, flags, self.method)
            + self._stamp
            + struct.pack("<LLLHH", self.crc, packed, raw, len(self.name), len(extra))
        )

    def local_header(self) -> bytes:
        extra = b""
        big = self.item.size >= BIG
        if big:
            extra = struct.pack("<HHQQ", 1, 16, self.raw, self.packed)
        if self.padded:
            extra += struct.pack("<HH", 0xD935, self.padded - 4) + bytes(self.padded - 4)
        raw, packed = (BIG, BIG) if big else (self.raw, self.packed)
        return b"PK\3\4" + self._core(45 if big else 20, raw, packed, extra) + self.name + extra

    def directory_record(self) -> bytes:
        wide = [v for v in (self.raw, self.packed, self.offset) if v >= BIG]
        extra = struct.pack(f"<HH{len(wide)}Q", 1, 8 * len(wide), *wide) if wide else b""
        version = 45 if wide or self.item.size >= BIG else 20
        if os.name == "nt":
            system, attributes = 0, 0x10 if self.item.is_dir else 0x20
        else:
            system, attributes = 3, self.item.mode << 16 | (0x10 if self.item.is_dir else 0)
        return (
            b"PK\1\2"
            + struct.pack("<H", system << 8 | 45)
            + self._core(version, min(self.raw, BIG), min(self.packed, BIG), extra)
            + struct.pack("<HHHLL", len(self.comment), 0, 0, attributes, min(self.offset, BIG))
            + self.name
            + extra
            + self.comment
        )


def _overhead(name: bytes, comment: int = 0, padded: int = 0) -> tuple[int, int]:
    """Most bytes an entry adds (before its data, in the directory at the end)."""
    return 30 + len(name) + 20 + padded, 46 + len(name) + 28 + comment


class Box:
    """One zip of the set, planned or real."""

    TAIL = 22 + 76 + 100  # end records plus the set comment

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = self.TAIL
        self.items: list[tuple[str, int]] = []  # (name, original size)

    def room(self) -> int:
        return self.limit - self.used


class Shelf:
    """The zips that can still take files. First one with room wins."""

    def __init__(self, width: int, new_box: Callable[[], Box]) -> None:
        self.boxes: list[Box] = []
        self._open: list[Box] = []
        self._width = width
        self._new_box = new_box
        self.on_close: Callable[[Box], None] = lambda box: None

    def new(self) -> Box:
        if len(self._open) >= self._width:
            fullest = min(self._open, key=Box.room)
            self._open.remove(fullest)
            self.on_close(fullest)
        box = self._new_box()
        self.boxes.append(box)
        self._open.append(box)
        return box

    def find(self, cost: int) -> Box:
        for box in self._open:
            if box.room() >= cost:
                return box
        return self.new()


class ZipBox(Box):
    def __init__(self, limit: int, path: str) -> None:
        super().__init__(limit)
        self.path = path
        self.offset = 0
        self.entries: list[Entry] = []
        self._file: BinaryIO | None = None

    @property
    def file(self) -> BinaryIO:
        if self._file is None:
            self._file = open(self.path, "r+b" if os.path.exists(self.path) else "w+b", buffering=1 << 18)
            self._file.seek(self.offset)
        return self._file

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def write(self, data: bytes | memoryview) -> None:
        self.file.write(data)
        self.offset += len(data)
        self.used += len(data)

    def begin(self, entry: Entry, directory_cost: int) -> None:
        entry.offset = self.offset
        self.write(entry.local_header())
        self.used += directory_cost
        self.entries.append(entry)
        self.items.append((entry.name.decode(), entry.item.size))

    def finish(self, entry: Entry) -> None:
        """Fill in the header now that size and CRC are known."""
        self.file.seek(entry.offset)
        self.file.write(entry.local_header())
        self.file.seek(self.offset)
        self.items[-1] = (entry.name.decode(), entry.raw)

    def drop_last(self, directory_cost: int) -> Entry:
        entry = self.entries.pop()
        self.items.pop()
        self.used -= self.offset - entry.offset + directory_cost
        self.offset = entry.offset
        self.file.seek(entry.offset)
        self.file.truncate()
        return entry

    def seal(self, comment: bytes) -> None:
        start = self.offset
        directory = b"".join(entry.directory_record() for entry in self.entries)
        count, size = len(self.entries), len(directory)
        out = self.file
        out.write(directory)
        if count >= 0xFFFF or start >= BIG or size >= BIG:
            out.write(b"PK\6\6" + struct.pack("<QHHLLQQQQ", 44, 45, 45, 0, 0, count, count, size, start))
            out.write(b"PK\6\7" + struct.pack("<LQL", 0, start + size, 1))
        count = min(count, 0xFFFF)
        out.write(
            b"PK\5\6"
            + struct.pack("<HHHHLLH", 0, 0, count, count, min(size, BIG), min(start, BIG), len(comment))
            + comment
        )
        self.used = out.tell()
        self.close()
        if self.used > self.limit:
            raise AssertionError(f"{self.path} is {self.used} bytes, over the limit of {self.limit}")


# --- Planning ---


@dataclass(slots=True)
class Job:
    item: Item
    method: int
    estimate: int  # expected compressed size


@dataclass(slots=True)
class Plan:
    scan: Scan
    limit: int
    order: str
    jobs: list[Job]
    boxes: list[Box]
    exact: bool  # False when compressed sizes are estimated

    @property
    def raw_bytes(self) -> int:
        return sum(job.item.size for job in self.jobs)

    @property
    def zip_bytes(self) -> int:
        return sum(box.used for box in self.boxes)


def _deflate(data: bytes) -> bytes:
    packer = zlib.compressobj(6, zlib.DEFLATED, -15, 9)
    return packer.compress(data) + packer.flush()


_ratios: dict[tuple[str, int, float], float] = {}


def _probe(item: Item) -> float:
    """Compressed size as a fraction of the original, from three samples."""
    key = (item.path, item.size, item.mtime)
    if key not in _ratios:
        try:
            with open(item.path, "rb") as f:
                raw = packed = 0
                for spot in (0, item.size // 2, max(0, item.size - SAMPLE)):
                    f.seek(spot)
                    sample = f.read(SAMPLE)
                    raw += len(sample)
                    packed += len(_deflate(sample))
        except OSError:
            return 1.0  # the real run reports it
        _ratios[key] = packed / raw if raw else 1.0
    return _ratios[key]


def _workers() -> int:
    return max(2, min(16, os.cpu_count() or 4))


def make_plan(
    scan: Scan, limit: int, order: str = "Fewest zips", cancelled: Callable[[], bool] = lambda: False
) -> Plan:
    if limit < MIN_LIMIT:
        raise ZipSplitterError(f"The smallest size is {format_size(MIN_LIMIT)}.")

    # Probe every large file, and a few small ones per type to stand for the rest.
    probes: dict[int, Item] = {}
    per_type: dict[str, list[Item]] = {}
    for item in scan.items:
        if item.inside or item.is_dir or not item.size or item.extension in ALREADY_PACKED:
            continue
        if item.size > SMALL:
            probes[id(item)] = item
        elif len(samples := per_type.setdefault(item.extension, [])) < 12:
            samples.append(item)
            probes[id(item)] = item

    def probe(item: Item) -> float:
        if cancelled():
            raise Cancelled
        return _probe(item)

    with ThreadPoolExecutor(_workers()) as pool:
        ratio = dict(zip(probes, pool.map(probe, probes.values()), strict=True))
    type_ratio = {
        extension: min(1.0, sum(ratio[id(i)] * i.size for i in samples) / sum(i.size for i in samples))
        for extension, samples in per_type.items()
    }

    jobs = []
    for item in scan.items:
        if item.inside and not (item.is_dir or item.extension in ALREADY_PACKED) and item.packed < item.size * 0.97:
            # Still inside an archive: its own compression is the best guess, with a little room for ours.
            jobs.append(Job(item, DEFLATED, min(item.size, int(item.packed * 1.04) + 64)))
        elif item.is_dir or not item.size or item.extension in ALREADY_PACKED or item.inside:
            jobs.append(Job(item, STORED, item.size))
        elif item.size > SMALL:
            r = ratio[id(item)]
            stored = r > 0.97
            jobs.append(Job(item, STORED if stored else DEFLATED, item.size if stored else int(item.size * r)))
        else:
            jobs.append(Job(item, DEFLATED, int(item.size * type_ratio[item.extension])))

    key = ORDERS[order]
    if key:
        jobs.sort(key=lambda job: key(job.item))
    else:
        # Big files first, largest to smallest. The rest follows by name, so
        # neighbours stay together while they fill the gaps.
        large = limit // 10
        jobs.sort(key=lambda job: (0, -job.estimate, "") if job.estimate > large else (1, 0, job.item.name))

    shelf = Shelf(1 if key else OPEN_BOXES, lambda: Box(limit))
    for job in jobs:
        if cancelled():
            raise Cancelled
        left = job.estimate
        fixed = sum(_overhead(job.item.name.encode(errors="replace")))
        box = shelf.find(left + fixed)
        while True:
            piece = min(left, box.room() - fixed)
            box.used += piece + fixed
            share = piece / job.estimate if job.estimate else 1
            box.items.append((job.item.name, round(job.item.size * share)))
            left -= piece
            if left <= 0:
                break
            box = shelf.new()
    exact = all(job.method == STORED and not job.item.inside for job in jobs)
    return Plan(scan, limit, order, jobs, shelf.boxes, exact)


# --- Writing ---


@dataclass(slots=True)
class Result:
    folder: str
    zips: list[str]
    sizes: list[int]
    skipped: list[tuple[str, str]]
    split: list[str]  # files cut into parts
    raw_bytes: int
    seconds: float


@dataclass(slots=True)
class _Chunk:
    data: bytes
    raw: int
    crc: int
    method: int


@dataclass(slots=True)
class _Work:
    job: Job
    chunks: deque[Future[_Chunk]] = field(default_factory=deque)
    failed: bool = False

    def take(self) -> _Chunk:
        try:
            return self.chunks.popleft().result()
        except OSError as error:
            self.failed = True
            for future in self.chunks:
                future.cancel()
            self.chunks.clear()
            raise _ReadError(error) from error


class _ReadError(Exception):
    """A source file could not be read. The set goes on without it."""

    def __init__(self, cause: OSError) -> None:
        self.cause = cause


class ChangedWhileReading(OSError):
    def __init__(self) -> None:
        super().__init__(0, "it changed while being read")


def how_to_join(name: str, parts: list[str]) -> str:
    text = (
        f"This file was bigger than the size limit, so it was cut into {len(parts)} parts:\n{name}\n\n"
        "To get it back, do ONE of these:\n\n"
        "1. ZipSplitter: press 'Put a set back together' and pick any of the zips.\n"
        f"2. 7-Zip: unpack all zips into the same folder, then right-click {parts[0]} and choose\n"
        "   7-Zip > Combine files.\n"
    )
    # Somebody else will paste these lines, so a strange name may not turn into a command.
    if len(parts) > 40 or not name.isprintable():
        return text if name.isprintable() else text.replace(name, "".join(c if c.isprintable() else "?" for c in name))
    text += "3. Unpack all zips into the same folder, open a terminal there and run:\n\n"
    if not any(c in name for c in '"%'):
        text += "   Windows (cmd):  copy /b " + "+".join(f'"{p}"' for p in parts) + f' "{name}"\n'
    unix = ["'" + n.replace("'", "'\\''") + "'" for n in ("./" + p for p in [*parts, name])]
    return text + f"   Mac or Linux:   cat {' '.join(unix[:-1])} > {unix[-1]}\n"


class _ReadAhead:
    """Reads and compresses jobs on worker threads, a bounded number of blocks ahead."""

    def __init__(self, jobs: list[Job], limit: int, check: Callable[[], None]) -> None:
        self._check = check
        self._pool = ThreadPoolExecutor(_workers())
        self._queue: deque[_Work] = deque()
        # Small zips need small blocks, or a cut would leave a visible gap.
        self._deflate_block = max(SAMPLE, min(BLOCK[DEFLATED], limit // 32))
        self._feeder = self._submit(jobs)

    def __iter__(self) -> Iterator[_Work]:
        self.refill()
        while self._queue:
            yield self._queue[0]
            self._queue.popleft()
            self.refill()

    def refill(self) -> None:
        busy = sum(len(work.chunks) or 1 for work in self._queue)
        while busy < _workers() * 3 and next(self._feeder, False):
            busy += 1

    def close(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=True)

    def _submit(self, jobs: list[Job]) -> Iterator[bool]:
        for job in jobs:
            work, item = _Work(job), job.item
            self._queue.append(work)
            if item.is_dir:
                yield True
            elif item.size <= SMALL:
                work.chunks.append(self._pool.submit(self._read_small, item, job.method))
                yield True
            else:
                step = BLOCK[STORED] if job.method == STORED else self._deflate_block
                for start in range(0, item.size, step):
                    if work.failed:
                        break
                    size = min(step, item.size - start)
                    work.chunks.append(self._pool.submit(self._read_block, item, job.method, start, size))
                    yield True

    def _read_small(self, item: Item, method: int) -> _Chunk:
        self._check()
        with open(item.path, "rb") as f:
            data = f.read(SMALL + 1)
        if len(data) > SMALL:
            raise ChangedWhileReading
        crc = zlib.crc32(data)
        if method == DEFLATED:
            packed = _deflate(data)
            if len(packed) < len(data):
                return _Chunk(packed, len(data), crc, DEFLATED)
        return _Chunk(data, len(data), crc, STORED)

    def _read_block(self, item: Item, method: int, start: int, size: int) -> _Chunk:
        self._check()
        with open(item.path, "rb", buffering=0) as f:
            if os.fstat(f.fileno()).st_size != item.size:
                raise ChangedWhileReading
            f.seek(start)
            data = bytearray()
            while len(data) < size:
                piece = f.read(size - len(data))
                if not piece:
                    raise ChangedWhileReading
                data += piece
        raw = bytes(data)
        crc = zlib.crc32(raw)
        if method == DEFLATED:
            packer = zlib.compressobj(6, zlib.DEFLATED, -15, 9)
            return _Chunk(packer.compress(raw) + packer.flush(zlib.Z_SYNC_FLUSH), size, crc, method)
        return _Chunk(raw, size, crc, method)


class Packer:
    """Writes the zips of a plan. `run` blocks, the attributes can be read meanwhile."""

    def __init__(self, plan: Plan, output: str) -> None:
        self.plan = plan
        self.output = os.path.abspath(output)
        self.done_bytes = 0
        self.total_bytes = plan.raw_bytes
        self.current = ""
        self.shelf = Shelf(1 if ORDERS[plan.order] else OPEN_BOXES, self._new_box)
        self.shelf.on_close = lambda box: box.close()  # type: ignore[attr-defined]
        self.skipped = list(plan.scan.skipped)
        self.split: list[str] = []
        self._cancel = threading.Event()
        self._folder = ""
        self._taken: set[str] = set()
        self.phase = "packing"  # or "unpacking", while archives are opened first

    def cancel(self) -> None:
        self._cancel.set()

    def _check(self) -> None:
        if self._cancel.is_set():
            raise Cancelled

    def _new_box(self) -> ZipBox:
        path = os.path.join(self._folder, f"{len(self.shelf.boxes) + 1}.part")
        return ZipBox(self.plan.limit, path)

    def _look_again(self, unpacked: dict[str, str] | None = None) -> None:
        """Files may have come, gone or changed since the plan was shown."""
        old = self.plan
        sources = old.scan.sources or (old.scan.root,)
        found = scan_sources(sources, old.scan.exclude, old.scan.kind, self._cancel.is_set, unpacked)
        self.plan = make_plan(found, old.limit, old.order, self._cancel.is_set)
        self.total_bytes = self.plan.raw_bytes
        self.skipped = list(found.skipped)

    def _unpack(self, archives: list[str]) -> list[tuple[str, str]]:
        """Open the archives next to the output, then plan with their real files."""
        self.phase = "unpacking"
        keep: dict[str, set[str]] = {}
        for job in self.plan.jobs:
            if job.item.inside:
                keep.setdefault(job.item.path, set()).add(job.item.inside)
        # .7z and .rar always come out whole, zip and tar only with what the plan keeps.
        self.total_bytes = sum(
            self.plan.scan.archive_bytes.get(a, 0)
            if archive_ending(a) in NEEDS_BSDTAR or "*" in keep.get(a, ())
            else sum(job.item.size for job in self.plan.jobs if job.item.path == a and job.item.inside)
            for a in archives
        )
        free = shutil.disk_usage(self.output).free
        if free < self.total_bytes + self.plan.zip_bytes:
            raise ZipSplitterError(
                f"Not enough space: unpacking and zipping need {format_size(self.total_bytes + self.plan.zip_bytes)} "
                f"and only {format_size(free)} is free there."
            )
        self._unpacked = long_path(os.path.join(self.output, f".zipsplitter-unpack-{secrets.token_hex(6)}"))
        os.mkdir(self._unpacked)
        folders, problems = {}, []

        def progress(count: int) -> None:
            self.done_bytes += count

        for number, archive in enumerate(archives):
            self.current = os.path.basename(archive)
            folders[archive] = os.path.join(self._unpacked, str(number))
            os.mkdir(folders[archive])
            wanted = keep.get(archive, set())
            problems += unpack(
                archive, folders[archive], self._cancel.is_set, progress, None if "*" in wanted else wanted
            )
        self._look_again(folders)
        self.phase, self.done_bytes = "packing", 0
        return problems

    def run(self, look_again: bool = False) -> Result:
        started = time.perf_counter()
        archives = [s for s in self.plan.scan.sources if archive_ending(s) and not os.path.isdir(s)]
        self._unpacked = ""
        try:
            return self._run(look_again, archives, started)
        finally:
            if self._unpacked:
                shutil.rmtree(self._unpacked, ignore_errors=True)

    def _run(self, look_again: bool, archives: list[str], started: float) -> Result:
        if look_again and not archives:
            self._look_again()
        if not self.plan.jobs:
            raise ZipSplitterError("There are no files to zip.")
        for source in self.plan.scan.sources or (self.plan.scan.root,):
            if os.path.isdir(source) and is_inside(self.output, source):
                raise ZipSplitterError(
                    "Save the zips outside the folder you are splitting, or they would end up inside themselves."
                )
        created = False
        try:
            os.makedirs(self.output, exist_ok=True)
            if archives:
                problems = self._unpack(archives)
                self.skipped = list(dict.fromkeys(self.skipped + problems))  # listed once, also if seen twice
                self.total_bytes = self.plan.raw_bytes
                if not self.plan.jobs:
                    raise ZipSplitterError("There are no files to zip.")
            free = shutil.disk_usage(self.output).free
            if free < self.plan.zip_bytes:
                raise ZipSplitterError(
                    f"Not enough space: this needs {format_size(self.plan.zip_bytes)} "
                    f"and only {format_size(free)} is free there."
                )
            self._folder = long_path(os.path.join(self.output, f".zipsplitter-{secrets.token_hex(6)}"))
            os.mkdir(self._folder)
            created = True
            self._write_all()
            name = self.plan.scan.name
            zips, sizes = self._seal(name)
            folder = move_into_place(self._folder, self.output, f"{name} zips")
            created = False
        except OSError as error:
            raise ZipSplitterError(f"Could not write the zips: {describe_error(error)}.") from error
        finally:
            for box in self.shelf.boxes:
                try:
                    box.close()  # type: ignore[attr-defined]
                except OSError:
                    pass  # a full disk fails again on the flush, the folder goes away next
            if created:
                shutil.rmtree(self._folder, ignore_errors=True)
        return Result(
            folder,
            [os.path.join(folder, z) for z in zips],
            sizes,
            self.skipped,
            self.split,
            self.done_bytes,
            time.perf_counter() - started,
        )

    def _seal(self, name: str) -> tuple[list[str], list[int]]:
        self.shelf.boxes = [box for box in self.shelf.boxes if self._keep(box)]
        boxes: list[ZipBox] = self.shelf.boxes  # type: ignore[assignment]
        if not boxes:
            reason = f" ({self.skipped[0][0]}: {self.skipped[0][1]})" if self.skipped else ""
            raise ZipSplitterError(f"None of the files could be read{reason}.")
        total, set_id = len(boxes), secrets.token_hex(8)
        width = max(2, len(str(total)))
        names = []
        for number, box in enumerate(boxes, 1):
            self._check()
            names.append(f"{name}.zip" if total == 1 else f"{name}_{number:0{width}}_of_{total:0{width}}.zip")
            box.seal(json.dumps({"zipsplitter": 1, "set": set_id, "n": number, "of": total}).encode())
            os.rename(box.path, os.path.join(self._folder, names[-1]))
        return names, [box.used for box in boxes]

    @staticmethod
    def _keep(box: Box) -> bool:
        assert isinstance(box, ZipBox)
        if not box.entries:
            box.close()
            if os.path.exists(box.path):
                os.remove(box.path)
        return bool(box.entries)

    # Writing, on one thread

    def _write_all(self) -> None:
        # Names that a cut file may not use for its parts: "film.mp4" when film.mp4.002 exists.
        for job in self.plan.jobs:
            lower = job.item.name.lower()
            self._taken.add(lower)
            stem, _, ending = lower.rpartition(".")
            if ending.isdigit():
                self._taken.add(stem + ".#")
        ahead = _ReadAhead(self.plan.jobs, self.plan.limit, self._check)
        try:
            for work in ahead:
                self._check()
                item = work.job.item
                self.current = item.name
                if item.is_dir:
                    self._add(item, _Chunk(b"", 0, 0, STORED))
                    continue
                before = self.done_bytes
                try:
                    if item.size <= SMALL:
                        chunk = work.take()
                        self._add(item, chunk)
                        self.done_bytes += chunk.raw
                    else:
                        self._add_large(work, ahead)
                except _ReadError as error:
                    self.skipped.append((item.name, describe_error(error.cause)))
                    self.done_bytes = before
                    self.total_bytes -= item.size
        finally:
            ahead.close()

    def _add(self, item: Item, chunk: _Chunk, comment: bytes = b"") -> None:
        name = item.name.encode(errors="replace")
        before, directory = _overhead(name, len(comment))
        box = self.shelf.find(before + len(chunk.data) + directory)
        assert isinstance(box, ZipBox)
        entry = Entry(name, item, chunk.method, 0, 0, chunk.crc, chunk.raw, len(chunk.data), comment)
        box.begin(entry, directory)
        box.write(chunk.data)

    def _add_large(self, work: _Work, ahead: _ReadAhead) -> None:
        job, item = work.job, work.job.item
        name = item.name.encode(errors="replace")
        digits = max(3, len(str(item.size // (self.plan.limit // 2) + 2)))
        stem = item.name
        while self._taken & {f"{stem}.#".lower(), f"{stem}{JOIN_NOTE}".lower()}:
            stem += "_"
        suffix = len(stem) - len(item.name) + 1 + digits  # "file" to "file.001"
        padded = suffix + 4
        # A part says which file it belongs to and where, so a set can rebuild itself.
        file_id = secrets.token_hex(8)
        base = item.name.rsplit("/", 1)[-1]

        def part_comment(at: int) -> bytes:
            note = {"zipsplitter": 1, "id": file_id, "of": base, "at": at, "size": item.size}
            return json.dumps(note, ensure_ascii=False).encode(errors="replace")

        before, directory = _overhead(name, len(part_comment(item.size)) + suffix, padded)
        end = len(DEFLATE_END) if job.method == DEFLATED else 0
        written: list[tuple[ZipBox, Entry]] = []

        def begin(box: Box) -> tuple[ZipBox, Entry]:
            assert isinstance(box, ZipBox)
            entry = Entry(name, item, job.method, 0, padded)
            box.begin(entry, directory)
            written.append((box, entry))
            return box, entry

        def finish(box: ZipBox, entry: Entry) -> None:
            if end:
                box.write(DEFLATE_END)
                entry.packed += end
            box.finish(entry)

        def append(entry: Entry, box: ZipBox, data: bytes | memoryview, raw: int, crc: int) -> None:
            box.write(data)
            entry.crc = combine_crc(entry.crc, crc, raw)
            entry.raw += raw
            entry.packed += len(data)

        try:
            box, entry = begin(self.shelf.find(before + directory + end + int(job.estimate * 1.01)))
            while work.chunks:
                self._check()
                chunk = work.take()
                ahead.refill()
                data, raw, crc = memoryview(chunk.data), chunk.raw, chunk.crc
                while len(data) + end > box.room():
                    if len(written) == 1 and len(box.entries) > 1:
                        # It compressed worse than expected. Move it to an empty zip.
                        box, entry = self._move(box, directory, written)
                        continue
                    if job.method == STORED and (room := box.room()) > 0:
                        append(entry, box, data[:room], room, zlib.crc32(data[:room]))
                        data, raw = data[room:], raw - room
                        crc = zlib.crc32(data)
                    self._rename_part(entry, stem, len(written), digits, part_comment)
                    finish(box, entry)
                    box, entry = begin(self.shelf.new())
                append(entry, box, data, raw, crc)
                self.done_bytes += chunk.raw
            if len(written) > 1:
                self._rename_part(entry, stem, len(written), digits, part_comment)
            finish(box, entry)
        except _ReadError:
            for used_box, _ in reversed(written):
                used_box.drop_last(directory)
                used_box.close()  # there can be more of them than files that may be open
            raise

        if len(written) > 1:
            at = 0
            for _, part in written:
                part.comment = part_comment(at)
                at += part.raw
            self.split.append(item.name)
            parts = [part.name.decode().rsplit("/", 1)[-1] for _, part in written]
            text = how_to_join(base, parts).encode(errors="replace")
            note = Item("", f"{stem}{JOIN_NOTE}", len(text), time.time(), 0o100644)
            packed = _deflate(text)
            self._add(note, _Chunk(packed, len(text), zlib.crc32(text), DEFLATED), b'{"zipsplitter": "note"}')

    @staticmethod
    def _rename_part(entry: Entry, stem: str, number: int, digits: int, comment: Callable[[int], bytes]) -> None:
        # The header keeps its length: what the name gains, the padding gives up.
        full = entry.name
        entry.name = f"{stem}.{number:0{digits}}".encode(errors="replace")
        entry.padded -= len(entry.name) - len(full)

    def _move(self, box: ZipBox, directory: int, written: list[tuple[ZipBox, Entry]]) -> tuple[ZipBox, Entry]:
        entry = box.entries[-1]
        target = self.shelf.new()
        assert isinstance(target, ZipBox)
        source, start, left = box.file, entry.offset, box.offset - entry.offset
        target.begin(entry, directory)
        source.seek(start + len(entry.local_header()))
        left -= len(entry.local_header())
        while left:
            data = source.read(min(left, 1 << 22))
            target.write(data)
            left -= len(data)
        new_offset, entry.offset = entry.offset, start
        box.drop_last(directory)
        entry.offset = new_offset
        written[:] = [(target, entry)]
        return target, entry
