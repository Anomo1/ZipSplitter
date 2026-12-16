"""Builds dist/ZipSplitter.exe: one file, no Python needed. Run `python tools/build.py`."""

import os
import sys
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from zipsplitter import __version__  # noqa: E402

UNUSED = "PIL numpy pytest setuptools pip ssl unittest pydoc multiprocessing sqlite3 asyncio xml http email".split()

# What Windows shows under Properties > Details.
DETAILS = """VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3F, flags=0, OS=0x40004, fileType=1, subtype=0),
  kids=[
    StringFileInfo([StringTable("040904B0", [
      StringStruct("FileDescription", "ZipSplitter"),
      StringStruct("ProductName", "ZipSplitter"),
      StringStruct("FileVersion", "{version}"),
      StringStruct("ProductVersion", "{version}"),
      StringStruct("OriginalFilename", "ZipSplitter.exe"),
      StringStruct("LegalCopyright", "Apache License 2.0"),
    ])]),
    VarFileInfo([VarStruct("Translation", [1033, 1200])]),
  ],
)
"""


def main() -> None:
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    launcher, details = build / "launch.py", build / "details.txt"
    launcher.write_text("import sys\nfrom zipsplitter.__main__ import main\nsys.exit(main())\n", encoding="utf-8")
    numbers = (*map(int, __version__.split(".")), 0)  # noqa: RUF048
    details.write_text(DETAILS.format(numbers=numbers, version=__version__), encoding="utf-8")

    package = ROOT / "zipsplitter"
    arguments = ["--onefile", "--noconsole", "--noconfirm", "--clean", "--name=ZipSplitter", "--noupx"]
    arguments += [f"--paths={ROOT}", f"--distpath={ROOT / 'dist'}", f"--workpath={build}", f"--specpath={build}"]
    arguments += [f"--icon={package / 'icon.ico'}", f"--version-file={details}", "--collect-all=tkinterdnd2"]
    arguments += [f"--add-data={file}{os.pathsep}zipsplitter" for file in package.glob("icon*")]
    arguments += [f"--exclude-module={name}" for name in UNUSED]
    PyInstaller.__main__.run([*arguments, str(launcher)])


if __name__ == "__main__":
    main()
