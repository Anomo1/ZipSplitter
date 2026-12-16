"""Putting a set of zips back together into the original folder."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import struct
import threading
import time
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import IO, Any

from .files import Cancelled, ZipSplitterError, describe_error, format_size, long_path, move_into_place

# Everything the zip library is known to raise on a broken or hostile zip.
DAMAGE = (zipfile.BadZipFile, zlib.error, struct.error, EOFError, RuntimeError, ValueError, OverflowError)
_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?")


def _note(comment: bytes) -> dict[str, Any]:
    """What ZipSplitter wrote in a comment, empty for anything else."""
    try:
        note = json.loads(comment)
    except (ValueError, RecursionError):
        return {}
    return note if isinstance(note, dict) and "zipsplitter" in note else {}


def _safe_parts(name: str) -> list[str]:
    """Path inside the new folder. Zips come from other people, so nothing may climb out."""
    parts = name.replace("\\", "/").strip("/").split("/")
    if len(parts) > 100 or any(part in ("", ".", "..") or "\0" in part for part in parts):
        raise ZipSplitterError(f"These zips contain an unsafe file name: {name}")
    if os.name == "nt":
        parts = [re.sub(r'[<>:"|?*\x00-\x1f]', "_", part).rstrip(" .") or "_" for part in parts]
        parts = ["_" + part if _RESERVED.fullmatch(part) else part for part in parts]
    return parts


@dataclass(slots=True)
class JoinResult:
    folder: str
    files: int
    rebuilt: list[str]
    seconds: float


@dataclass(slots=True)
class _Target:
    """A cut file and its parts."""

    path: str
    size: int
    mtime: float
    pieces: list[tuple[int, str, zipfile.ZipInfo]] = field(default_factory=list)  # (position, zip, part)


class Joiner:
    """`run` blocks, the attributes can be read meanwhile."""

    def __init__(self, source: str, output: str | None = None) -> None:
        self.source = os.path.abspath(source)
        folder = self.source if os.path.isdir(self.source) else os.path.dirname(self.source)
        self.output = os.path.abspath(output) if output else folder
        self.done_bytes = 0
        self.total_bytes = 0
        self.current = ""
        self._cancel = threading.Event()
        self._downloaded = False

    def cancel(self) -> None:
        self._cancel.set()

    def _check(self) -> None:
        if self._cancel.is_set():
            raise Cancelled

    def run(self) -> JoinResult:
        started = time.perf_counter()
        zips = self._find_set()
        self._downloaded = any(_from_internet(path) for path in zips)
        temp, created = "", False
        try:
            members, targets, root = self._read_contents(zips)
            os.makedirs(self.output, exist_ok=True)
            free = shutil.disk_usage(self.output).free
            if free < self.total_bytes:
                raise ZipSplitterError(
                    f"Not enough space: this needs {format_size(self.total_bytes)} "
                    f"and only {format_size(free)} is free there."
                )
            temp = long_path(os.path.join(self.output, f".zipsplitter-{secrets.token_hex(6)}"))
            os.mkdir(temp)
            created = True
            for target in targets.values():
                target.path = os.path.join(temp, target.path)

            with ThreadPoolExecutor(min(8, os.cpu_count() or 4)) as pool:
                work = [pool.submit(self._extract, path, members[path], temp) for path in zips]
                work += [pool.submit(self._rebuild, target) for target in targets.values()]
                try:
                    for future in work:
                        future.result()
                except BaseException:
                    self._cancel.set()
                    raise
            folder = move_into_place(os.path.join(temp, root), self.output, root)
        except DAMAGE as error:
            raise ZipSplitterError(f"One of the zips is damaged. Download it again. ({error})") from error
        except FileExistsError as error:
            name = os.path.basename(error.filename or "")
            raise ZipSplitterError(f"Two files in this set have the same name: {name}") from error
        except OSError as error:
            raise ZipSplitterError(f"Could not unpack: {describe_error(error)}.") from error
        finally:
            if created:
                shutil.rmtree(temp, ignore_errors=True)
        files = sum(len(m) for m in members.values())
        return JoinResult(
            folder,
            files + len(targets),
            [os.path.basename(t.path) for t in targets.values()],
            time.perf_counter() - started,
        )

    def _mark(self, path: str) -> None:
        """Windows warns about files from the internet. Unpacking may not wash that off."""
        if self._downloaded:
            try:
                with open(path + ":Zone.Identifier", "w") as f:
                    f.write("[ZoneTransfer]\nZoneId=3\n")
            except OSError:
                pass  # a drive without this feature, like a FAT stick

    def _find_set(self) -> list[str]:
        if os.path.isdir(self.source):
            folder, picked = self.source, None
        elif os.path.isfile(self.source):
            folder, picked = os.path.dirname(self.source), self.source
        else:
            raise ZipSplitterError("That file or folder does not exist.")

        sets: dict[str, dict[int, str]] = {}
        totals: dict[str, int] = {}
        wanted = None
        for name in sorted(os.listdir(folder)):
            path = os.path.join(folder, name)
            if not name.lower().endswith(".zip"):
                continue
            try:
                with zipfile.ZipFile(long_path(path)) as z:
                    note = _note(z.comment)
            except (*DAMAGE, OSError) as error:
                if picked and os.path.samefile(path, picked):
                    raise ZipSplitterError("That zip is damaged. Download it again.") from error
                continue
            set_id, number, total = note.get("set"), note.get("n"), note.get("of")
            if not (isinstance(set_id, str) and isinstance(number, int) and isinstance(total, int)):
                continue
            sets.setdefault(set_id, {}).setdefault(number, long_path(path))
            totals[set_id] = total
            if picked and os.path.samefile(path, picked):
                wanted = set_id
        if picked and wanted is None:
            raise ZipSplitterError("That zip was not made by this version of ZipSplitter. Just unpack it.")
        if wanted is None:
            if not sets:
                raise ZipSplitterError("There are no ZipSplitter zips in that folder.")
            if len(sets) > 1:
                raise ZipSplitterError(f"That folder has {len(sets)} different sets. Pick one zip of the set you want.")
            wanted = next(iter(sets))
        found, total = sets[wanted], totals[wanted]
        missing = total - len(found)
        if missing > 0:
            numbers = [str(n) for n in range(1, min(total, 100_000) + 1) if n not in found][:8]
            more = " and more" if missing > 8 else ""
            raise ZipSplitterError(
                f"{missing} of the {total} zips {'is' if missing == 1 else 'are'} missing: "
                f"number {', '.join(numbers)}{more}. Put them in the same folder."
            )
        return [found[number] for number in sorted(found)]

    def _read_contents(self, zips: list[str]) -> tuple[dict[str, list[zipfile.ZipInfo]], dict[str, _Target], str]:
        members: dict[str, list[zipfile.ZipInfo]] = {}
        targets: dict[str, _Target] = {}
        roots: set[str] = set()
        for path in zips:
            self._check()
            with zipfile.ZipFile(path) as z:
                members[path] = []
                for info in z.infolist():
                    note = _note(info.comment)
                    if note.get("zipsplitter") == "note":
                        continue
                    parts = _safe_parts(info.filename)
                    if len(parts) == 1 and not info.is_dir():
                        raise ZipSplitterError("These zips do not hold one folder, so they cannot be put together.")
                    if info.flag_bits & 1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                        # Never written by ZipSplitter. The other methods also unpack without a memory limit.
                        raise ZipSplitterError(f"{info.filename} is packed in a way ZipSplitter does not use.")
                    roots.add(parts[0])
                    self.total_bytes += info.file_size
                    if "id" not in note:
                        members[path].append(info)
                        continue
                    base, at, size = note.get("of"), note.get("at"), note.get("size")
                    if not (isinstance(base, str) and isinstance(at, int) and isinstance(size, int)):
                        raise ZipSplitterError(f"The part {info.filename} has a damaged label.")
                    target = targets.setdefault(
                        str(note["id"]),
                        _Target(os.path.join(*parts[:-1], _safe_parts(base)[-1]), size, _mtime(info)),
                    )
                    target.pieces.append((at, path, info))
        for target in targets.values():
            position = 0
            target.pieces.sort(key=lambda piece: piece[0])
            for at, _, info in target.pieces:
                if at != position:
                    position = -1
                    break
                position += info.file_size
            if position != target.size or len(target.pieces) < 2:
                raise ZipSplitterError(f"Parts of {os.path.basename(target.path)} are missing.")
        if len(roots) != 1:
            raise ZipSplitterError("These zips do not hold one folder, so they cannot be put together.")
        return members, targets, roots.pop()

    def _extract(self, path: str, infos: list[zipfile.ZipInfo], temp: str) -> None:
        with zipfile.ZipFile(path) as z:
            for info in infos:
                place = os.path.join(temp, *_safe_parts(info.filename))
                if info.is_dir():
                    os.makedirs(place, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(place), exist_ok=True)
                with open(place, "xb") as out:
                    self._copy(z, info, out)
                self._mark(place)
                os.utime(place, (_mtime(info),) * 2)
                if os.name != "nt" and (mode := info.external_attr >> 16 & 0o777):
                    os.chmod(place, mode | 0o600)

    def _rebuild(self, target: _Target) -> None:
        # Front to back. Writing the parts side by side makes a disk fill every gap with zeros first.
        os.makedirs(os.path.dirname(target.path), exist_ok=True)
        with open(target.path, "xb") as out:
            for _, path, info in target.pieces:
                with zipfile.ZipFile(path) as z:
                    self._copy(z, info, out)
        self._mark(target.path)
        os.utime(target.path, (target.mtime, target.mtime))

    def _copy(self, z: zipfile.ZipFile, info: zipfile.ZipInfo, out: IO[bytes]) -> None:
        self._check()
        self.current = info.filename
        with z.open(info) as source:
            while data := source.read(1 << 20):
                self._check()
                out.write(data)
                self.done_bytes += len(data)


def _from_internet(path: str) -> bool:
    if os.name != "nt":
        return False
    try:
        with open(path + ":Zone.Identifier", errors="replace") as f:
            return re.search(r"ZoneId=[34]", f.read(4096)) is not None
    except OSError:
        return False


def _mtime(info: zipfile.ZipInfo) -> float:
    try:
        return time.mktime((*info.date_time, 0, 0, -1))
    except (OverflowError, ValueError):
        return time.time()
