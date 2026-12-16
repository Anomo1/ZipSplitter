# ZipSplitter

Desktop app and command line tool that splits a folder into zips under a size limit. Python, tkinter, one dependency (tkinterdnd2, optional).

## How to

- Install for development: `pip install -e .[dev]`
- Run the window: `python -m zipsplitter`. Without it: `python -m zipsplitter FOLDER --size "20 MB"`, `--join ZIP`
- Build the exe: `python tools/build.py`, writes `dist/ZipSplitter.exe` (not committed)
- Release: set `__version__`, add a CHANGELOG section, push a tag like `v0.2.0`. GitHub Actions tests, builds and publishes the exe. The README download link always points to the latest release.
- Redraw the icon: `python tools/make_icon.py`

Where things are:
- `zipsplitter/files.py`: sizes, paths, reading a folder
- `zipsplitter/pack.py`: planning and writing the zips
- `zipsplitter/join.py`: putting a set back together
- `zipsplitter/app.py`: the window. `__main__.py`: the command line
- `docs/`: the website (GitHub Pages serves this folder at anomo1.github.io/ZipSplitter) and the pictures in the README. Retake them when the window changes. The version and size limits are also in `docs/index.html`.

Traps:
- `pack.py` writes the zip container itself, because `zipfile` cannot append data that other threads compressed. Change it only with the tests open.
- One thread writes. A file that fails to read is undone by cutting the end off the zip, so its entry must be the last one in it.
- A header keeps its length when a whole file becomes `name.001`: padding in the extra field gives up the bytes.
- A set knows itself by JSON in the zip comment, a part by JSON in its entry comment. File names do not matter, browsers rename them.
- Zips given to `join.py` come from strangers. Every name goes through `_safe_parts`.
- MB is 1,000,000 bytes on purpose: it fits under both meanings.
- Tk calls wait for Python's lock. Keep `setswitchinterval` in `start`, without it the window stalls over a second while packing.
- Size presets go out of date. Check the service's own help page before changing one.

## Verify

`ruff check . && ruff format --check . && mypy && python -m pytest -q`
