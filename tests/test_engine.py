"""The promises: every zip fits, every zip opens, nothing is lost, nothing half done stays behind."""

from __future__ import annotations

import json
import math
import os
import random
import sys
import threading
import time
import zipfile
import zlib
from pathlib import Path

import pytest

from zipsplitter import pack
from zipsplitter.__main__ import main
from zipsplitter.files import Cancelled, ZipSplitterError, format_size, parse_size, scan
from zipsplitter.join import Joiner
from zipsplitter.pack import ORDERS, Packer, combine_crc, make_plan

MB = 1_000_000


def noise(size: int, seed: int = 1) -> bytes:
    return random.Random(seed).randbytes(size)


def text(size: int, seed: int = 1) -> bytes:
    words = [b"%x" % random.Random(seed * 1000 + n).getrandbits(40) for n in range(500)]
    out = b" ".join(random.Random(seed).choices(words, k=size // 8 + 1))
    return (out * 2)[:size]


def write(root: Path, files: dict[str, bytes]) -> Path:
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def contents(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
        if p.is_file() or not any(p.iterdir())
    }


def split(source: Path, out: Path, limit: int = MB, order: str = "Fewest zips", **options) -> pack.Result:
    result = Packer(make_plan(scan(str(source), **options), limit, order), str(out)).run()
    for path in result.zips:
        assert os.path.getsize(path) <= limit
        with zipfile.ZipFile(path) as z:
            assert z.testzip() is None
    assert not [n for n in os.listdir(out) if n.startswith(".zipsplitter")]
    return result


def check_round_trip(source: Path, result: pack.Result, out: Path) -> None:
    joined = Joiner(result.zips[0], str(out)).run()
    assert contents(Path(joined.folder)) == contents(source)
    assert joined.files == sum(1 for data in contents(source).values())


@pytest.fixture
def mixed(tmp_path: Path) -> Path:
    files = {f"photos/{n}.jpg": noise(40_000 + n * 9_000, n) for n in range(25)}
    files |= {f"notes/{n // 20}/{n}.txt": text(200 + n * 37, n) for n in range(150)}
    files |= {
        "film.mp4": noise(3_700_001, 90),
        "server.log": text(9_000_000, 91),
        "small enough.log": text(2_000_000, 92),
        "empty.txt": b"",
        "ünïcode 日本 'quote'.bin": noise(1_400_000, 93),
        "no_extension": text(5_000),
    }
    root = write(tmp_path / "Holiday", files)
    (root / "empty folder" / "deeper").mkdir(parents=True)
    return root


@pytest.mark.parametrize("order", ORDERS)
def test_every_order_fits_opens_and_comes_back(mixed: Path, tmp_path: Path, order: str) -> None:
    result = split(mixed, tmp_path / "out", order=order)
    assert not result.skipped
    assert {os.path.basename(n) for n in result.split} >= {"film.mp4", "ünïcode 日本 'quote'.bin"}
    check_round_trip(mixed, result, tmp_path / "back")


def test_packs_tightly(mixed: Path, tmp_path: Path) -> None:
    result = split(mixed, tmp_path / "out")
    assert len(result.zips) <= math.ceil(sum(result.sizes) / MB) + 1


def test_random_folders(tmp_path: Path) -> None:
    for seed in range(12):
        rnd = random.Random(seed)
        files = {}
        for n in range(rnd.randint(1, 60)):
            size = int(10 ** rnd.uniform(0, 6.6))
            extension = rnd.choice([".jpg", ".txt", ".bin"])
            data = text(size, n) if rnd.random() < 0.5 else noise(size, n)
            files[f"{rnd.choice('abc')}/{n}{extension}"] = data
        source = write(tmp_path / f"s{seed}", files)
        result = split(source, tmp_path / f"o{seed}", rnd.randint(MB, 5 * MB), rnd.choice(list(ORDERS)))
        check_round_trip(source, result, tmp_path / f"b{seed}")


def test_parts_join_by_plain_concatenation(tmp_path: Path) -> None:
    data = noise(2_500_000)
    result = split(write(tmp_path / "s", {"film.mp4": data}), tmp_path / "out")
    parts = {}
    note = ""
    for path in result.zips:
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                if name.endswith(".txt"):
                    note = z.read(name).decode()
                else:
                    parts[name] = z.read(name)
    assert sorted(parts) == [f"s/film.mp4.{n:03}" for n in range(1, len(parts) + 1)]
    assert b"".join(parts[name] for name in sorted(parts)) == data
    assert 'copy /b "film.mp4.001"+"film.mp4.002"' in note


def test_estimate_that_was_wrong_moves_the_file(tmp_path: Path) -> None:
    # The samples at the start, middle and end compress well, the rest does not.
    soft = b"a" * 70_000
    sneaky = soft + noise(330_000, 1) + soft * 2 + noise(330_000, 2) + soft
    files = {f"{n}.dat": sneaky[n:] for n in range(4)} | {"p.jpg": noise(300_000)}
    source = write(tmp_path / "s", files)
    result = split(source, tmp_path / "out")
    assert not result.split
    check_round_trip(source, result, tmp_path / "back")


def test_old_and_future_dates(tmp_path: Path) -> None:
    source = write(tmp_path / "s", {"old.txt": b"1", "new.txt": b"2"})
    os.utime(source / "old.txt", (86400, 86400))
    os.utime(source / "new.txt", (5e9, 5e9))
    check_round_trip(source, split(source, tmp_path / "out"), tmp_path / "back")


def test_never_overwrites(tmp_path: Path) -> None:
    source = write(tmp_path / "s", {"a.txt": b"hello"})
    folders = [split(source, tmp_path / "out").folder for _ in range(3)]
    assert [os.path.basename(f) for f in folders] == ["s zips", "s zips (2)", "s zips (3)"]
    result = split(source, tmp_path / "out")
    assert os.listdir(result.folder) == ["s.zip"]
    back = [Joiner(result.folder, str(tmp_path / "back")).run().folder for _ in range(2)]
    assert [os.path.basename(f) for f in back] == ["s", "s (2)"]


def test_file_that_disappears_is_reported(tmp_path: Path) -> None:
    source = write(
        tmp_path / "s", {"a.txt": b"hello", "gone.txt": b"x", "big.bin": noise(2_500_000), "shrunk.mp4": noise(9 * MB)}
    )
    plan = make_plan(scan(str(source)), MB)
    (source / "gone.txt").unlink()
    (source / "big.bin").unlink()
    (source / "shrunk.mp4").write_bytes(b"now short")
    result = Packer(plan, str(tmp_path / "out")).run()
    assert sorted(name for name, _ in result.skipped) == ["s/big.bin", "s/gone.txt", "s/shrunk.mp4"]
    assert [zipfile.ZipFile(z).namelist() for z in result.zips] == [["s/a.txt"]]


def test_read_error_in_the_middle_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = write(tmp_path / "s", {"bad.mp4": noise(30 * MB), "good.mp4": noise(1_500_000, 2), "a.jpg": noise(900)})
    real = pack._ReadAhead._read_block

    def failing(self, item, method, start, size):  # type: ignore[no-untyped-def]
        if item.name.endswith("bad.mp4") and start >= 20 * MB:
            raise OSError(5, "disk error")
        return real(self, item, method, start, size)

    monkeypatch.setattr(pack._ReadAhead, "_read_block", failing)
    result = split(source, tmp_path / "out", 2 * MB)
    assert result.skipped == [("s/bad.mp4", "disk error")]
    (source / "bad.mp4").unlink()
    check_round_trip(source, result, tmp_path / "back")


def test_cancel_leaves_nothing(tmp_path: Path) -> None:
    source = write(tmp_path / "s", {f"{n}.log": text(3 * MB, n) for n in range(12)})
    packer = Packer(make_plan(scan(str(source)), MB), str(tmp_path / "out"))
    failure: list[BaseException] = []

    def run() -> None:
        try:
            packer.run()
        except BaseException as error:
            failure.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    while not packer.done_bytes and thread.is_alive():
        time.sleep(0.001)
    packer.cancel()
    thread.join(10)
    assert isinstance(failure[0], Cancelled)
    assert os.listdir(tmp_path / "out") == []


def test_refuses_what_cannot_work(tmp_path: Path) -> None:
    source = write(tmp_path / "s", {"a.txt": b"hello", "sub/b.txt": b"x"})
    with pytest.raises(ZipSplitterError, match="outside"):
        split(source, source / "sub")
    with pytest.raises(ZipSplitterError, match="smallest"):
        split(source, tmp_path, 10)
    with pytest.raises(ZipSplitterError, match="no files"):
        split(source, tmp_path, kind="Videos")
    with pytest.raises(ZipSplitterError, match="does not exist"):
        scan(str(tmp_path / "nope"))


def test_exclude_and_kind(tmp_path: Path) -> None:
    source = write(
        tmp_path / "s",
        {"a.mp4": b"1", "b.TXT": b"2", "node_modules/x.js": b"3", "Thumbs.db": b"4", "c~1.tmp": b"5", "d.jpg": b"6"},
    )
    names = [i.name for i in scan(str(source), ["mp4", " .txt", "node_modules", "thumbs.db", "*.tmp", ""]).items]
    assert names == ["s/d.jpg"]
    assert [i.name for i in scan(str(source), kind="Photos").items] == ["s/d.jpg"]


def test_join_explains_what_is_wrong(mixed: Path, tmp_path: Path) -> None:
    result = split(mixed, tmp_path / "out")
    os.rename(result.zips[1], tmp_path / "moved.zip")
    with pytest.raises(ZipSplitterError, match=r"1 of the \d+ zips is missing: number 2\."):
        Joiner(result.folder).run()
    os.rename(tmp_path / "moved.zip", Path(result.folder) / "Holiday_02 (1).zip")  # a browser renamed it
    check_round_trip(mixed, result, tmp_path / "back")

    data = bytearray(Path(result.zips[0]).read_bytes())
    data[len(data) // 3] ^= 0xFF
    Path(result.zips[0]).write_bytes(data)
    with pytest.raises(ZipSplitterError, match="damaged"):
        Joiner(result.folder, str(tmp_path / "broken")).run()
    assert os.listdir(tmp_path / "broken") == []


@pytest.mark.parametrize("name", ["../evil.txt", "s/../../evil.txt", "s/..\\..\\evil.txt"])
def test_join_cannot_write_outside(tmp_path: Path, name: str) -> None:
    (tmp_path / "in").mkdir()
    with zipfile.ZipFile(tmp_path / "in" / "x.zip", "w") as z:
        z.writestr(name, "boo")
        z.comment = json.dumps({"zipsplitter": 1, "set": "a", "n": 1, "of": 1}).encode()
    with pytest.raises(ZipSplitterError, match="unsafe"):
        Joiner(str(tmp_path / "in")).run()
    assert not list(tmp_path.rglob("evil.txt"))


def test_huge_offsets_use_zip64(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pack, "BIG", 1_000_000)  # exercise the 4 GB paths without 4 GB
    source = write(tmp_path / "s", {"a.mp4": noise(1_500_000), "b.mp4": noise(1_200_000, 2), "c.txt": text(900)})
    result = Packer(make_plan(scan(str(source)), 9 * MB), str(tmp_path / "out")).run()
    # Python reads 0xFFFFFFFF as the marker, so only check the records hold the real numbers.
    raw = Path(result.zips[0]).read_bytes()
    assert b"PK\6\6" in raw and b"PK\6\7" in raw
    assert (1_500_000).to_bytes(8, "little") * 2 in raw


def test_junction_does_not_loop(tmp_path: Path) -> None:
    source = write(tmp_path / "s", {"a/b.txt": b"x"})
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(source), str(source / "a" / "loop"))
    else:
        (source / "a" / "loop").symlink_to(source)
    found = scan(str(source))
    assert [i.name for i in found.items] == ["s/a/b.txt"]
    assert found.skipped == [("s/a/loop/", "a link to another folder")]


def test_long_paths(tmp_path: Path) -> None:
    from zipsplitter.files import long_path

    deep = long_path(str(tmp_path / "s" / "/".join(["x" * 60] * 6)))
    os.makedirs(deep)
    with open(os.path.join(deep, "a.txt"), "wb") as f:
        f.write(b"deep")
    result = split(tmp_path / "s", tmp_path / "out")
    joined = Joiner(result.zips[0], str(tmp_path / "back")).run()
    back = os.path.join(long_path(joined.folder), *["x" * 60] * 6, "a.txt")
    assert open(back, "rb").read() == b"deep"


@pytest.mark.parametrize(
    "typed, size",
    [("20 MB", 20 * MB), ("2gb", 2000 * MB), ("1,5 GB", 1500 * MB), ("700", 700 * MB), ("10 MiB", 10 << 20)]
    + [("500k", 500_000), ("4 G", 4000 * MB)]
    + [(bad, None) for bad in ("", "0", "-5 MB", "inf GB", "nan", "MB", "5 XB", "1e9 GB", "5 5 MB")],
)
def test_parse_size(typed: str, size: int | None) -> None:
    assert parse_size(typed) == size


def test_format_size() -> None:
    sizes = [0, 999, 1000, 18_000_000, 1_500_000, 999_960_000, 2_000_000_000, 1_234_000_000_000]
    assert [format_size(s) for s in sizes] == ["0 B", "999 B", "1 KB", "18 MB", "1.5 MB", "1 GB", "2 GB", "1234 GB"]


def test_combine_crc() -> None:
    for length in (0, 1, 7, 4096, 99_999):
        a, b = noise(1234), noise(length, 2)
        assert combine_crc(zlib.crc32(a), zlib.crc32(b), length) == zlib.crc32(a + b)


def test_command_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    source = write(tmp_path / "s", {"a.jpg": noise(1_500_000)})
    monkeypatch.setattr(sys, "argv", ["zipsplitter", str(source), "--size", "1 MB"])
    assert main() == 0
    assert "2 zips in" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["zipsplitter", "--join", str(tmp_path / "s zips"), "--to", str(tmp_path / "b")])
    assert main() == 0
    assert contents(tmp_path / "b" / "s") == contents(source)
    monkeypatch.setattr(sys, "argv", ["zipsplitter", str(source), "--size", "huge"])
    assert main() == 1


def test_looks_again_before_packing(tmp_path: Path) -> None:
    source = write(tmp_path / "s", {"a.txt": b"hello", "skip.tmp": b"x"})
    packer = Packer(make_plan(scan(str(source), ["tmp"]), MB), str(tmp_path / "out"))
    write(source, {"new.txt": b"came later", "other.tmp": b"x"})
    result = packer.run(look_again=True)
    assert zipfile.ZipFile(result.zips[0]).namelist() == ["s/a.txt", "s/new.txt"]


def test_parts_never_share_a_name_with_a_real_file(tmp_path: Path) -> None:
    files = {"film.mp4": noise(2_500_000), "Film.mp4.002": b"leftover", "b.mp4": noise(1_200_000, 2)}
    source = write(tmp_path / "s", {**files, "b.mp4 - how to join.txt": b"mine"})
    result = split(source, tmp_path / "out")
    names = [n.lower() for z in result.zips for n in zipfile.ZipFile(z).namelist()]
    assert len(names) == len(set(names))
    check_round_trip(source, result, tmp_path / "back")


def test_rollback_closes_its_zips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = write(tmp_path / "s", {"bad.mp4": noise(90 * MB), "ok.jpg": b"x"})
    real = pack._ReadAhead._read_block
    boxes_open = []

    def failing(self, item, method, start, size):  # type: ignore[no-untyped-def]
        if start > 80 * MB:
            raise OSError(5, "disk error")
        return real(self, item, method, start, size)

    def add(self, *args):  # type: ignore[no-untyped-def]
        boxes_open.append(sum(box._file is not None for box in self.shelf.boxes))
        return real_add(self, *args)

    real_add = Packer._add
    monkeypatch.setattr(pack._ReadAhead, "_read_block", failing)
    monkeypatch.setattr(Packer, "_add", add)
    result = split(source, tmp_path / "out")
    assert boxes_open == [0]
    assert [name for name, _ in result.skipped] == ["s/bad.mp4"]


def test_join_waits_for_a_locked_file(tmp_path: Path) -> None:
    result = split(write(tmp_path / "s", {"a/b.txt": b"x" * 500}), tmp_path / "out")
    from zipsplitter import join

    real = join.move_into_place

    def held(source: str, folder: str, name: str) -> str:
        f = open(os.path.join(source, "a", "b.txt"), "rb")
        threading.Timer(0.6, f.close).start()
        return real(source, folder, name)

    join.move_into_place = held
    try:
        check_round_trip(tmp_path / "s", result, tmp_path / "back")
    finally:
        join.move_into_place = real


def hostile(folder: Path, entries: list[tuple[str, bytes, dict[str, object] | None]], method: int = 0) -> str:
    folder.mkdir()
    with zipfile.ZipFile(folder / "x.zip", "w", method) as z:
        for name, data, note in entries:
            info = zipfile.ZipInfo(name)
            info.compress_type = method
            if note:
                info.comment = json.dumps({"zipsplitter": 1, **note}).encode()
            z.writestr(info, data)
        z.comment = json.dumps({"zipsplitter": 1, "set": "a", "n": 1, "of": 1}).encode()
    return str(folder)


def part(at: int, size: int) -> dict[str, object]:
    return {"id": "i", "of": "f.bin", "at": at, "size": size}


@pytest.mark.parametrize(
    "entries, method",
    [
        ([("Holiday.cmd", b"calc", None)], zipfile.ZIP_STORED),
        ([("s/f.1", b"x", part(3 * 10**8, 0)), ("s/f.2", b"x", part(3 * 10**8 + 1, 0))], zipfile.ZIP_STORED),
        ([("s/f.1", b"x", part(0, 1)), ("s/f.2", b"x", part(10**30, 1))], zipfile.ZIP_STORED),
        ([("s/f.1", b"x", part(-1, 1)), ("s/f.2", b"x", part(0, 1))], zipfile.ZIP_STORED),
        ([("s/a.txt", b"x" * 9999, None)], zipfile.ZIP_BZIP2),
        ([("s/" + "d/" * 3000, b"", None)], zipfile.ZIP_STORED),
        ([("s/a", b"x", None), ("s/a/b", b"x", None)], zipfile.ZIP_STORED),
    ],
    ids=["program instead of folder", "gap", "far away", "negative", "bzip2 bomb", "very deep", "file as folder"],
)
def test_join_refuses_hostile_sets(tmp_path: Path, entries: list, method: int) -> None:  # type: ignore[type-arg]
    folder = hostile(tmp_path / "in", entries, method)
    with pytest.raises(ZipSplitterError):
        Joiner(folder, str(tmp_path / "out")).run()
    assert not (tmp_path / "out").exists() or os.listdir(tmp_path / "out") == []


def test_stray_broken_zips_do_not_block_a_set(tmp_path: Path) -> None:
    source = write(tmp_path / "s", {"a.txt": b"hello"})
    result = split(source, tmp_path / "out")
    with zipfile.ZipFile(Path(result.folder) / "nested.zip", "w") as z:
        z.comment = b"[" * 60_000
    (Path(result.folder) / "noise.zip").write_bytes(noise(5000))
    joined = Joiner(result.folder, str(tmp_path / "back")).run()
    assert contents(Path(joined.folder)) == contents(source)


@pytest.mark.skipif(os.name != "nt", reason="Windows marks downloads, others do not")
def test_downloaded_zips_stay_marked(tmp_path: Path) -> None:
    source = write(tmp_path / "s", {"a.docm": b"hello", "big.mp4": noise(1_500_000)})
    result = split(source, tmp_path / "out")
    with open(result.zips[0] + ":Zone.Identifier", "w") as f:
        f.write("[ZoneTransfer]\nZoneId=3\n")
    joined = Joiner(result.zips[0], str(tmp_path / "back")).run()
    for name in ("a.docm", "big.mp4"):
        assert "ZoneId=3" in open(os.path.join(joined.folder, name) + ":Zone.Identifier").read()


def test_join_note_cannot_carry_a_command() -> None:
    plain = pack.how_to_join("film.mp4", ["film.mp4.001", "film.mp4.002"])
    assert 'copy /b "film.mp4.001"+"film.mp4.002" "film.mp4"' in plain
    for name in ('a" & calc & ".bin', "a%PATH%.bin"):
        assert "copy /b" not in pack.how_to_join(name, [name + ".001", name + ".002"])
    assert "\ncalc" not in pack.how_to_join("a\ncalc", ["a\ncalc.001", "a\ncalc.002"])
