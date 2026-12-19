"""Sizes, paths and reading a folder."""

from __future__ import annotations

import fnmatch
import os
import re
import stat
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

KINDS = {
    "Photos": frozenset(
        ".jpg .jpeg .png .gif .bmp .tif .tiff .webp .heic .heif .avif .raw .cr2 .cr3 .nef .arw .dng .ico .svg".split()
    ),
    "Videos": frozenset(".mp4 .mkv .avi .mov .wmv .flv .webm .m4v .mpg .mpeg .mts .m2ts .3gp".split()),
    "Audio": frozenset(".mp3 .wav .flac .aac .ogg .opus .m4a .wma .aif .aiff".split()),
    "Documents": frozenset(".pdf .doc .docx .txt .rtf .odt .ods .odp .xls .xlsx .ppt .pptx .csv .md .epub".split()),
}

_UNITS = {"": 1_000_000, "k": 1_000, "m": 1_000_000, "g": 1_000_000_000, "t": 1_000_000_000_000}
_BINARY_UNITS = {"k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}


class ZipSplitterError(Exception):
    """A problem worth showing to the user as it is written."""


class Cancelled(Exception):
    """The user stopped the job."""


def parse_size(text: str) -> int | None:
    """'20 MB', '1,5gb', '700' (MB) or '10 MiB' in bytes, None when it is not a size.

    MB means 1,000,000 bytes. Services disagree on what a megabyte is, and the
    smaller meaning fits under both.
    """
    match = re.fullmatch(r"\s*(\d{1,9}(?:[.,]\d{1,6})?)\s*(?:([kmgt])(i?)b?)?\s*", text, re.IGNORECASE)
    if not match:
        return None
    unit = (match[2] or "").lower()
    size = int(float(match[1].replace(",", ".")) * (_BINARY_UNITS if match[3] else _UNITS)[unit])
    return size or None


def format_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 999.5 or unit == "GB":
            digits = 0 if unit in ("B", "KB") or size >= 99.95 else 1
            return f"{size:.{digits}f}".removesuffix(".0") + f" {unit}"
        size /= 1000
    raise AssertionError


def long_path(path: str) -> str:
    """Absolute path that Windows accepts past 260 characters."""
    path = os.path.abspath(path)
    if os.name != "nt" or path.startswith("\\\\?\\"):
        return path
    return "\\\\?\\UNC" + path[1:] if path.startswith("\\\\") else "\\\\?\\" + path


def is_inside(path: str, folder: str) -> bool:
    path, folder = (os.path.normcase(os.path.realpath(p)) for p in (path, folder))
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def free_name(folder: str, name: str) -> str:
    """Path for `name` in `folder` that does not exist yet: 'x', 'x (2)', 'x (3)'."""
    path, number = os.path.join(folder, name), 2
    while os.path.lexists(path):
        path, number = os.path.join(folder, f"{name} ({number})"), number + 1
    return path


def move_into_place(source: str, folder: str, name: str) -> str:
    """Show a finished folder in one step, under a free name. Returns its new path."""
    for attempt in range(40):
        target = free_name(folder, name)
        try:
            os.rename(source, long_path(target))
            return target
        except OSError:
            # A virus scanner can hold a new file for a moment.
            if attempt == 39:
                raise
            time.sleep(0.25)
    raise AssertionError


_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?")


def safe_parts(name: str) -> list[str]:
    """A path from someone else's archive, made safe: nothing may climb out of the folder it goes into."""
    parts = [part for part in name.replace("\\", "/").split("/") if part not in ("", ".")]
    if not parts or len(parts) > 100 or any(part == ".." or "\0" in part for part in parts):
        raise ZipSplitterError(f"These zips contain an unsafe file name: {name}")
    if os.name == "nt":
        parts = [re.sub(r'[<>:"|?*\x00-\x1f]', "_", part).rstrip(" .") or "_" for part in parts]
        parts = ["_" + part if _RESERVED.fullmatch(part) else part for part in parts]
    return parts


def describe_error(error: OSError) -> str:
    if isinstance(error, FileNotFoundError):
        return "it is gone"
    if isinstance(error, PermissionError):
        return "in use or no permission"
    return error.strerror or str(error)


@dataclass(slots=True)
class Item:
    path: str
    name: str  # path inside the zip, with forward slashes
    size: int
    mtime: float
    mode: int
    is_dir: bool = False
    packed: int = -1  # size inside the archive it comes from
    inside: str = ""  # its name in that archive (path is then the archive), "" for a normal file

    @property
    def extension(self) -> str:
        return os.path.splitext(self.name)[1].lower()


@dataclass(slots=True)
class Scan:
    root: str
    name: str
    items: list[Item] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (name, reason)
    exclude: tuple[str, ...] = ()
    kind: str | None = None
    sources: tuple[str, ...] = ()  # what was dropped in: folders, files, archives
    archive_bytes: dict[str, int] = field(default_factory=dict)  # everything in each archive


def excluder(patterns: Iterable[str]) -> Callable[[str], bool]:
    exact: set[str] = set()
    extensions: set[str] = set()
    globs: list[str] = []
    for pattern in (p.strip().lower() for p in patterns):
        if not pattern:
            continue
        if any(c in pattern for c in "*?["):
            globs.append(pattern)
        else:
            exact.add(pattern)
            extensions.add("." + pattern.lstrip("."))

    def excluded(name: str) -> bool:
        name = name.lower()
        return (
            name in exact or os.path.splitext(name)[1] in extensions or any(fnmatch.fnmatchcase(name, g) for g in globs)
        )

    return excluded


def walk(
    result: Scan,
    start: str,
    rel: str,
    excluded: Callable[[str], bool],
    wanted: frozenset[str] | None,
    cancelled: Callable[[], bool],
    follow_file_links: bool = True,
) -> None:
    """Add a folder and everything under it to `result`, inside the set as `rel`.
    Excluded names also prune whole folders, like node_modules."""
    pending = [(start, rel)]
    while pending:
        path, rel = pending.pop()
        if cancelled():
            raise Cancelled
        try:
            with os.scandir(path) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
            own = os.stat(path)
        except OSError as error:
            result.skipped.append((rel + "/", describe_error(error)))
            continue
        if not entries and not wanted:
            result.items.append(Item(path, rel + "/", 0, own.st_mtime, own.st_mode, True))
        for entry in entries:
            if excluded(entry.name):
                continue
            entry_rel = f"{rel}/{entry.name}"
            try:
                if entry.is_dir():
                    # Links and junctions can point back up and loop forever.
                    tag = getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0)
                    if entry.is_symlink() or tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1):
                        result.skipped.append((entry_rel + "/", "a link to another folder"))
                    else:
                        pending.append((entry.path, entry_rel))
                    continue
                if wanted and os.path.splitext(entry.name)[1].lower() not in wanted:
                    continue
                if not follow_file_links and entry.is_symlink():
                    # From an archive: a link could point at any file on this computer.
                    result.skipped.append((entry_rel, "a link"))
                    continue
                info = entry.stat()
                if stat.S_ISREG(info.st_mode):
                    result.items.append(Item(entry.path, entry_rel, info.st_size, info.st_mtime, info.st_mode))
                else:
                    result.skipped.append((entry_rel, "not a regular file"))
            except OSError as error:
                result.skipped.append((entry_rel, describe_error(error)))


def scan(
    folder: str,
    exclude: Iterable[str] = (),
    kind: str | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> Scan:
    """Read one folder."""
    folder = os.path.abspath(folder)
    if not os.path.isdir(folder):
        raise ZipSplitterError("That folder does not exist.")
    name = os.path.basename(folder) or re.sub(r"\W+", "", folder) + " drive"
    exclude = tuple(exclude)
    result = Scan(folder, name, exclude=exclude, kind=kind, sources=(folder,))
    walk(result, long_path(folder), name, excluder(exclude), KINDS[kind] if kind else None, cancelled)
    return result
