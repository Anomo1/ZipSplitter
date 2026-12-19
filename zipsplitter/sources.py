"""What can go in: folders, single files and archives, in any mix.

An archive is only listed while the plan is shown. Its files are unpacked next to
the output when the zips are made, and that copy is removed afterwards.
"""

from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import tarfile
import threading
import time
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import cache
from typing import IO

from .files import (
    KINDS,
    Cancelled,
    Item,
    Scan,
    ZipSplitterError,
    describe_error,
    excluder,
    long_path,
    safe_parts,
    walk,
)

# Longest first, so "x.tar.gz" is not taken for a plain ".gz".
ARCHIVES = (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst", ".tgz", ".tbz", ".tbz2", ".txz", ".tzst", ".zip", ".tar")
NEEDS_BSDTAR = (".7z", ".rar", ".tar.zst", ".tzst")
FILE_MODE, DIR_MODE = 0o100644, 0o040755
NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW: no black box flashes up
READABLE_ZIP = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA)


def archive_ending(path: str) -> str:
    """The archive ending of a file name ('.tar.gz'), or '' when it is not an archive."""
    name = os.path.basename(path).lower()
    return next((ending for ending in (*ARCHIVES, ".7z", ".rar") if name.endswith(ending)), "")


def stem(path: str) -> str:
    name = os.path.basename(path.rstrip("/\\")) or path
    ending = archive_ending(name) or os.path.splitext(name)[1]
    return name[: len(name) - len(ending)] or name


@cache
def bsdtar() -> str | None:
    """A tar that reads 7z and rar: built into Windows 10 and 11, often called bsdtar elsewhere."""
    windows = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "tar.exe")
    for tool in (windows if os.name == "nt" else None, shutil.which("bsdtar"), shutil.which("tar")):
        if not tool or not os.path.isfile(tool):
            continue
        try:
            version = subprocess.run(
                [tool, "--version"], capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW
            ).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if "bsdtar" in version:
            return tool
    return None


@dataclass(slots=True)
class Member:
    name: str  # safe path inside the archive, forward slashes, no trailing slash
    size: int
    mtime: float
    is_dir: bool
    packed: int  # bytes it takes in the archive, -1 when the format does not say


def _zip_time(info: zipfile.ZipInfo) -> float:
    try:
        return time.mktime((*info.date_time, 0, 0, -1))
    except (OverflowError, ValueError):
        return 0.0


def _safe(name: str, skipped: list[tuple[str, str]], label: str) -> str | None:
    try:
        return "/".join(safe_parts(name))
    except ZipSplitterError:
        skipped.append((f"{label}/{name}", "an unsafe name"))
        return None


def _list_zip(path: str, label: str, skipped: list[tuple[str, str]]) -> Iterator[Member]:
    with zipfile.ZipFile(long_path(path)) as z:
        for info in z.infolist():
            if info.flag_bits & 1:
                raise ZipSplitterError(
                    f"{os.path.basename(path)} is protected with a password. Unpack it yourself, then drop the folder."
                )
            name = _safe(info.filename, skipped, label)
            if name is None:
                continue
            if info.compress_type not in READABLE_ZIP:
                skipped.append((f"{label}/{name}", "packed in a way ZipSplitter cannot read, unpack it yourself"))
                continue
            yield Member(name, info.file_size, _zip_time(info), info.is_dir(), info.compress_size)


def _list_tar(path: str, label: str, skipped: list[tuple[str, str]], cancelled: Callable[[], bool]) -> Iterator[Member]:
    with tarfile.open(long_path(path), "r|*") as tar:
        for info in tar:
            if cancelled():
                raise Cancelled
            name = _safe(info.name, skipped, label)
            if name is None:
                continue
            if info.isfile() or info.isdir():
                yield Member(name, info.size, float(info.mtime), info.isdir(), -1)
            else:
                skipped.append((f"{label}/{name}", "a link" if info.issym() or info.islnk() else "not a regular file"))


_MTREE = re.compile(rb"^\./(\S+)((?: \w+=\S+)*)$")


def _unescape(raw: bytes) -> str:
    return re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), raw).decode("utf-8", errors="replace")


def _list_bsdtar(path: str, label: str, skipped: list[tuple[str, str]], cancelled: Callable[[], bool]) -> list[Member]:
    tool = bsdtar()
    if not tool:
        raise ZipSplitterError(
            f"Opening {archive_ending(path)} files needs Windows 10 or 11, or bsdtar on Mac and Linux. "
            "Unpack it yourself, then drop the folder."
        )
    command = [tool, "-cf", "-", "--format", "mtree", "--options", "!all,type,size,time", "@" + _ascii_path(path, "")]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    members: list[Member] = []
    assert process.stdout
    try:
        for line in process.stdout:
            if cancelled():
                raise Cancelled
            match = _MTREE.match(line.rstrip(b"\r\n"))
            if not match:
                continue
            fields = dict(part.split(b"=", 1) for part in match[2].split())
            name = _safe(_unescape(match[1]), skipped, label)
            kind = fields.get(b"type", b"file")
            if name is None:
                continue
            if kind not in (b"file", b"dir"):
                skipped.append((f"{label}/{name}", "a link" if kind == b"link" else "not a regular file"))
                continue
            size = int(fields.get(b"size", b"0"))
            members.append(Member(name, size, float(fields.get(b"time", b"0")), kind == b"dir", -1))
    finally:
        process.kill() if process.poll() is None and cancelled() else process.wait()
    return members


def list_archive(
    path: str, label: str, skipped: list[tuple[str, str]], cancelled: Callable[[], bool] = lambda: False
) -> list[Member]:
    """What is in an archive, with every name made safe. Raises when it cannot be read at all."""
    ending = archive_ending(path)
    try:
        if ending in NEEDS_BSDTAR or ending not in ARCHIVES:
            members = _list_bsdtar(path, label, skipped, cancelled)
        elif ending == ".zip":
            members = list(_list_zip(path, label, skipped))
        else:
            members = list(_list_tar(path, label, skipped, cancelled))
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, OSError, ValueError) as error:
        raise ZipSplitterError(f"{os.path.basename(path)} could not be opened. Is it damaged? ({error})") from error
    # Formats that do not say how small each file got: share the archive's own size out.
    total = sum(m.size for m in members) or 1
    share = min(1.0, os.path.getsize(path) / total)
    for member in members:
        if member.packed < 0:
            member.packed = round(member.size * share)
    return members


def top_folder(names: Iterable[str]) -> str | None:
    """The one folder everything sits in, if there is exactly one: 'Holiday' in Holiday.zip."""
    names = list(names)
    tops = {name.split("/")[0] for name in names}
    if len(tops) != 1 or not any("/" in name for name in names):
        return None
    top = tops.pop()
    return top if all(name == top or name.startswith(top + "/") for name in names) else None


def unpack(
    path: str,
    into: str,
    cancelled: Callable[[], bool],
    progress: Callable[[int], None],
    keep: set[str] | None = None,
) -> list[tuple[str, str]]:
    """Unpack an archive into an empty folder. `keep` limits it to these member names.
    Returns what was left out and why."""
    label = stem(path)
    ending = archive_ending(path)
    if ending in NEEDS_BSDTAR or ending not in ARCHIVES:
        return _unpack_bsdtar(path, into, label, cancelled, progress)
    skipped: list[tuple[str, str]] = []

    def take(name: str | None, source_of: Callable[[], IO[bytes]], size: int, mtime: float, is_dir: bool) -> None:
        if name is None or (keep is not None and name not in keep and not is_dir):
            return
        target = os.path.join(into, *name.split("/"))
        if is_dir:
            os.makedirs(target, exist_ok=True)
            return
        try:
            with source_of() as source:
                _write(source, target, size, mtime, cancelled, progress)
        except FileExistsError:
            # A.txt and a.txt, or a file stored twice: Windows has room for one of them.
            skipped.append((f"{label}/{name}", "same name as another file in the archive"))

    try:
        if ending == ".zip":
            with zipfile.ZipFile(long_path(path)) as z:
                for info in z.infolist():
                    if info.compress_type in READABLE_ZIP and not info.flag_bits & 1:
                        name = _safe(info.filename, [], label)
                        take(name, _opener(z, info), info.file_size, _zip_time(info), info.is_dir())
        else:
            with tarfile.open(long_path(path), "r|*") as tar:
                for member in tar:
                    if member.isfile() or member.isdir():
                        take(
                            _safe(member.name, [], label),
                            _opener(tar, member),
                            member.size,
                            float(member.mtime),
                            member.isdir(),
                        )
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, RuntimeError, ValueError) as error:
        raise ZipSplitterError(f"{os.path.basename(path)} is damaged and could not be unpacked. ({error})") from error
    return skipped


def _opener(
    archive: zipfile.ZipFile | tarfile.TarFile, member: zipfile.ZipInfo | tarfile.TarInfo
) -> Callable[[], IO[bytes]]:
    def open_member() -> IO[bytes]:
        if isinstance(archive, zipfile.ZipFile):
            assert isinstance(member, zipfile.ZipInfo)
            return archive.open(member)
        assert isinstance(member, tarfile.TarInfo)
        stream = archive.extractfile(member)
        assert stream
        return stream

    return open_member


def _write(source, target: str, size: int, mtime: float, cancelled, progress) -> None:  # type: ignore[no-untyped-def]
    os.makedirs(os.path.dirname(target), exist_ok=True)
    written = 0
    with open(target, "xb") as out:
        while data := source.read(1 << 20):
            if cancelled():
                raise Cancelled
            written += len(data)
            if written > size:
                # More comes out than the archive promised: a trick to fill the disk.
                raise ZipSplitterError(f"{os.path.basename(target)} unpacks to more than it should. It is damaged.")
            out.write(data)
            progress(len(data))
    os.utime(target, (mtime, mtime))


def _ascii_path(path: str, room: str) -> str:
    """Windows' tar cannot open a path with letters like é or 日. Find it another name it can open."""
    if path.isascii() or os.name != "nt":
        return path
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.kernel32.GetShortPathNameW(path, buffer, len(buffer)) and buffer.value.isascii():
        return buffer.value
    alias = os.path.join(room, "archive" + archive_ending(path))
    try:
        os.link(path, alias)  # same drive: costs nothing
    except OSError:
        shutil.copyfile(path, alias)
    return alias


def _unpack_bsdtar(path: str, into: str, label: str, cancelled, progress) -> list[tuple[str, str]]:  # type: ignore[no-untyped-def]
    tool = bsdtar()
    if not tool:
        raise ZipSplitterError(f"Opening {archive_ending(path)} files needs Windows 10 or 11, or bsdtar.")
    readable = _ascii_path(path, os.path.dirname(into))
    if not os.path.basename(into).isascii():
        raise ZipSplitterError("Save the zips in a folder whose name has only plain letters, for .7z and .rar.")
    listed: list[tuple[str, str]] = []
    members = list_archive(readable, label, listed, cancelled)
    sizes = {m.name: m.size for m in members}
    links = {name.split("/", 1)[1] for name, reason in listed if "/" in name}
    # bsdtar refuses names with .. and absolute paths by itself. Links are never followed later.
    process = subprocess.Popen(
        [tool, "-xvf", readable, "-C", into], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=NO_WINDOW
    )
    lines: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()

    def read() -> None:
        assert process.stderr
        for raw in process.stderr:
            lines.put(raw)
        lines.put(None)

    threading.Thread(target=read, daemon=True).start()
    problems: list[tuple[str, str]] = []
    fatal: list[tuple[str, str]] = []
    current, finished = "", 0
    try:
        while True:
            if cancelled():
                raise Cancelled
            try:
                raw = lines.get(timeout=0.15)
            except queue.Empty:
                # One big file can take minutes: count what is on disk already.
                if current:
                    try:
                        progress(os.path.getsize(os.path.join(into, current)) - finished)
                        finished = os.path.getsize(os.path.join(into, current))
                    except OSError:
                        pass
                continue
            if raw is None:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            name, _, trouble = line[2:].partition(": ") if line.startswith("x ") else ("", "", line)
            if name:
                progress(sizes.get(current, 0) - finished if current else 0)
                current, finished = name.rstrip("/"), 0
            if not trouble or "Error exit delayed" in trouble:
                continue
            trouble = trouble.removeprefix("tar.exe: ").removeprefix("tar: ")[:160]
            if name and name.rstrip("/") in links:
                continue  # a link, already listed as left out
            (problems if name else fatal).append((f"{label}/{name}" if name else label, trouble))
        if current:
            progress(sizes.get(current, 0) - finished)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
    if fatal or (process.returncode and not problems and not links):
        reason = fatal[0][1] if fatal else "it stopped with an error"
        raise ZipSplitterError(f"{os.path.basename(path)} could not be unpacked: {reason}")
    return listed + problems


def is_set_zip(path: str) -> bool:
    """A zip made by ZipSplitter, which should be put back together rather than split again."""
    if not path.lower().endswith(".zip") or not os.path.isfile(path):
        return False
    from .join import _note  # a set marks itself in the zip comment

    try:
        with zipfile.ZipFile(long_path(path)) as z:
            return "set" in _note(z.comment)
    except (zipfile.BadZipFile, OSError, ValueError, EOFError):
        return False


def _name_for(sources: list[str]) -> str:
    if len(sources) == 1:
        source = sources[0]
        return (
            (os.path.basename(source) or re.sub(r"\W+", "", source) + " drive")
            if os.path.isdir(source)
            else stem(source)
        )
    parent = os.path.commonpath([os.path.dirname(s) for s in sources]) if len({s[:2] for s in sources}) == 1 else ""
    return os.path.basename(parent) or "Files"


def scan_sources(
    sources: Iterable[str],
    exclude: Iterable[str] = (),
    kind: str | None = None,
    cancelled: Callable[[], bool] = lambda: False,
    unpacked: dict[str, str] | None = None,
) -> Scan:
    """Read everything that goes into one set. `unpacked` maps archives to folders they were unpacked into."""
    sources = [os.path.abspath(s) for s in sources]
    if not sources:
        raise ZipSplitterError("There is nothing to zip.")
    for source in sources:
        if not os.path.exists(source):
            raise ZipSplitterError(f"{os.path.basename(source) or source} does not exist.")
    exclude = tuple(exclude)
    single = len(sources) == 1
    result = Scan(sources[0], _name_for(sources), exclude=exclude, kind=kind, sources=tuple(sources))
    excluded = excluder(exclude)
    wanted = KINDS[kind] if kind else None
    labels: set[str] = set()

    def place(label: str, is_file: bool = False) -> str:
        """Where a source goes inside the set, never on top of another one."""
        if single:
            return result.name
        base, ending = os.path.splitext(label) if is_file else (label, "")
        unique, number = label, 2
        while unique.lower() in labels:
            unique, number = f"{base} ({number}){ending}", number + 1
        labels.add(unique.lower())
        return f"{result.name}/{unique}"

    for source in sources:
        if cancelled():
            raise Cancelled
        if os.path.isdir(source):
            walk(result, long_path(source), place(os.path.basename(source) or result.name), excluded, wanted, cancelled)
        elif archive_ending(source):
            _add_archive(result, source, single, place, excluded, wanted, cancelled, (unpacked or {}).get(source))
        else:
            name = os.path.basename(source)
            if excluded(name) or (wanted and os.path.splitext(name)[1].lower() not in wanted):
                continue
            try:
                info = os.stat(source)
            except OSError as error:
                result.skipped.append((name, describe_error(error)))
                continue
            rel = f"{result.name}/{name}" if single else place(name, is_file=True)
            result.items.append(Item(long_path(source), rel, info.st_size, info.st_mtime, info.st_mode))
    return result


def _add_archive(  # type: ignore[no-untyped-def]
    result: Scan, source: str, single: bool, place, excluded, wanted, cancelled, folder: str | None
) -> None:
    label = stem(source)
    try:
        members = list_archive(source, label, result.skipped, cancelled)
    except ZipSplitterError as error:
        if archive_ending(source) not in NEEDS_BSDTAR or "needs" in str(error):
            raise
        members = []
    names = [m.name for m in members]
    result.archive_bytes[source] = sum(m.size for m in members) or os.path.getsize(source)
    top = top_folder(names)
    if single and top:
        result.name = top  # Holiday.zip holding Holiday/ becomes Holiday, not Holiday/Holiday
    base = place(top or label)

    if folder is not None:  # unpacked: the real files count
        start = os.path.join(folder, top) if top and os.path.isdir(os.path.join(folder, top)) else folder
        walk(result, long_path(start), base, excluded, wanted, cancelled, follow_file_links=False)
        return
    if not members:
        # Windows' reader could not list it. Plan with the archive as one piece, the real run looks inside.
        info = os.stat(source)
        name = os.path.basename(source)
        result.items.append(
            Item(source, f"{base}/{name}", info.st_size, info.st_mtime, FILE_MODE, packed=info.st_size, inside="*")
        )
        return
    holders = {name.rsplit("/", 1)[0] for name in names if "/" in name}
    for member in members:
        parts = member.name.split("/")
        if top:
            parts = parts[1:]
            if not parts:
                continue
        if any(excluded(part) for part in parts):
            continue
        if member.is_dir:
            if wanted or member.name in holders:
                continue  # only empty folders are kept as their own entry
            rel = f"{base}/{'/'.join(parts)}/"
        else:
            if wanted and os.path.splitext(parts[-1])[1].lower() not in wanted:
                continue
            rel = f"{base}/{'/'.join(parts)}"
        mode = DIR_MODE if member.is_dir else FILE_MODE
        result.items.append(
            Item(source, rel, member.size, member.mtime, mode, member.is_dir, packed=member.packed, inside=member.name)
        )
