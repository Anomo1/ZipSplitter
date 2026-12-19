"""Start the window, or run without one when --size or --join is given."""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time

from . import __version__
from .files import KINDS, Cancelled, ZipSplitterError, format_size, parse_size
from .join import Joiner
from .pack import ORDERS, Packer, make_plan
from .sources import scan_sources


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zipsplitter", description="Split folders, files or archives into zips that all fit a size limit."
    )
    parser.add_argument(
        "sources", nargs="*", metavar="SOURCE", help="folders, files or archives (.zip, .7z, .rar, .tar.gz)"
    )
    parser.add_argument("--size", help="largest zip, like '20 MB' or '2 GB'")
    parser.add_argument("--to", metavar="DIR", help="where the result goes (default: next to the source)")
    parser.add_argument("--order", choices=[o.lower() for o in ORDERS], default="fewest zips")
    parser.add_argument("--only", choices=[k.lower() for k in KINDS], help="take one kind of file")
    parser.add_argument("--exclude", default="", help="names to leave out, like 'node_modules, *.tmp, mp4'")
    parser.add_argument("--join", metavar="ZIP", help="put a set back together (a zip of it, or its folder)")
    parser.add_argument("--version", action="version", version=__version__)
    return parser


def _run_with_progress(job: Packer | Joiner):  # type: ignore[no-untyped-def]
    finished = threading.Event()

    def show() -> None:
        while not finished.wait(0.2):
            share = min(1.0, job.done_bytes / job.total_bytes) if job.total_bytes else 0
            print(f"\r{share:4.0%}", end="", file=sys.stderr, flush=True)

    watcher = threading.Thread(target=show, daemon=True)
    if sys.stderr and sys.stderr.isatty():
        watcher.start()
    try:
        return job.run()
    finally:
        finished.set()
        if watcher.is_alive():
            watcher.join()
            print("\r    \r", end="", file=sys.stderr)


def _command_line(args: argparse.Namespace) -> None:
    if args.join:
        joined = _run_with_progress(Joiner(args.join, args.to))
        print(f"{joined.files} files back in {joined.folder}")
        return
    limit = parse_size(args.size)
    if not limit:
        raise ZipSplitterError(f"'{args.size}' is not a size. Try '20 MB' or '2 GB'.")
    if not args.sources:
        raise ZipSplitterError("What should be zipped? Add a folder, file or archive.")
    started = time.perf_counter()
    found = scan_sources(args.sources, args.exclude.split(","), args.only and args.only.capitalize())
    plan = make_plan(found, limit, args.order.capitalize())
    result = _run_with_progress(Packer(plan, args.to or os.path.dirname(found.root)))
    for path, size in zip(result.zips, result.sizes, strict=True):
        print(f"{format_size(size):>8}  {os.path.basename(path)}")
    print(f"{len(result.zips)} zips in {result.folder} ({time.perf_counter() - started:.1f} s)")
    for name, reason in result.skipped:
        print(f"left out: {name} ({reason})", file=sys.stderr)


def main() -> int:
    args = _parser().parse_args()
    if not (args.size or args.join):
        from .app import start

        start(args.sources)
        return 0
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        _command_line(args)
    except ZipSplitterError as error:
        print(f"zipsplitter: {error}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, Cancelled):
        print("zipsplitter: stopped, nothing was left behind", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
