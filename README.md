<div align="center">

<img src="zipsplitter/icon.png" width="112" alt="ZipSplitter icon: a block cut in two by a pink zipper in the shape of a Z">

# ZipSplitter

**Splits big folders, files and archives into separate zip files that each stay under a size limit:<br>20 MB for Discord, 18 MB for email, 2 GB for Telegram, or your own.**

[![Tests](https://github.com/Anomo1/ZipSplitter/actions/workflows/test.yml/badge.svg)](https://github.com/Anomo1/ZipSplitter/actions/workflows/test.yml)
[![Latest release](https://img.shields.io/github/v/release/Anomo1/ZipSplitter?color=12352d)](https://github.com/Anomo1/ZipSplitter/releases/latest)
[![License](https://img.shields.io/badge/license-Apache%202.0-12352d)](LICENSE)

### [Download for Windows](https://github.com/Anomo1/ZipSplitter/releases/latest/download/ZipSplitter.exe)

Free, one file, nothing to install. Windows 10 and 11. [Website](https://anomo1.github.io/ZipSplitter/)

<img src="docs/demo.gif" width="785" alt="A folder is dropped in, the plan appears, and the bars fill up while the zips are made">

<sub>Recorded in real time: 6,287 files, 1.4 GB, packed for Discord.</sub>

</div>

## Why

Discord takes 20 MB, email about 18, Telegram 2 GB. Your holiday folder is 10 GB. Sorting files into zips by hand is an evening gone, and the "split archive" of other programs gives pieces that are mostly useless until somebody has all of them and the right program.

ZipSplitter makes normal zips. Each one opens by itself, on anything.

## What it does

- **Takes anything:** folders, single files, or archives (.zip, .7z, .rar, .tar.gz and more), alone or mixed. Archives are opened for you.
- **No zip is ever over the limit.** Files are placed by their real compressed size, not a guess.
- **As few zips as possible.** Small files fill the gaps that big ones leave.
- **Cuts files that are bigger than the limit** and puts them back together with one click, with every byte checked.
- **The receiver needs nothing special.** A cut file comes with a note on how to join it without this app.
- **Uses every processor core,** and does not waste time compressing photos and videos that will not shrink.
- **Never leaves a mess.** The finished set appears all at once. Stop it or run out of disk space, and no loose ends stay behind. Nothing is ever overwritten.
- **Tells you what it could not read** instead of leaving it out quietly.
- **Stays on your computer.** No account, no upload, no tracking.

## How to use it

| 1. Drop folders, files or archives and pick a size | 2. Press the button |
|---|---|
| ![The plan: bars that show how full every zip will be](docs/plan.png) | ![The zips are ready](docs/done.png) |

**Putting a set back together.** Click *Put a set back together* and pick any zip of the set. It finds the others, tells you if one is missing, and rebuilds the original folder.

<img src="docs/join.png" width="490" alt="All back: the folder is restored and checked">

You only need this when a file was cut. Otherwise, just unpack the zips.

## Sizes

| Choice | Limit | Why |
|---|---|---|
| Email | 18 MB | Gmail allows 25 MB, but mailing a file makes it a third bigger |
| Discord | 20 MB | Free accounts since August 2026 |
| Telegram, WhatsApp | 2 GB | Per file |
| My own | anything from 1 MB | `700 MB`, `1.5 GB`, `10 MiB` |

1 MB is 1,000,000 bytes here. Windows counts in 1,048,576, so it shows slightly smaller numbers. The zips fit either way.

## Compared with other ways

| | ZipSplitter | 7-Zip or WinRAR volumes | zipsplit (Info-ZIP) |
|---|---|---|---|
| Each zip opens by itself | Yes | No, it needs the other pieces | Yes |
| A file bigger than the limit | Cut, and joined again later | Cut | Not possible |
| The receiver needs | Anything that opens zips | 7-Zip, WinRAR or similar | Anything that opens zips |
| Best for | Sharing folders through apps with a limit | Strong compression and encryption | Scripts, with zips up to 2 GB |

## Speed

The same folder (6,287 files, 1.4 GB, limit 50 MB) on the same PC with 16 threads:

| | 0.1.0 | 0.2.0 |
|---|---|---|
| First run | 111 s | 8.9 s |
| Files already in memory | 58 s | 4.4 s |
| Zips over the limit | 1 (180 MB) | 0 |

## Command line

Works on Windows, Mac and Linux with Python 3.10 or newer.

```
pip install git+https://github.com/Anomo1/ZipSplitter

zipsplitter                                        # opens the window
zipsplitter "D:/Holiday" --size "20 MB"            # split a folder
zipsplitter backup.7z film.mp4 --size "2 GB"        # or archives and files, mixed
zipsplitter "D:/Project" --size "2 GB" --exclude "node_modules, *.tmp"
zipsplitter --join "D:/Holiday zips"               # put it back together
zipsplitter --help
```

## Questions

**How do I split a folder into several zip files with a maximum size?** Drop the folder into ZipSplitter, pick the size, press the button. You get as few zips as possible, none over that size.

**Can I put in a .zip, .7z or .rar?** Yes. ZipSplitter opens it, and repacks what is inside into zips that fit. A 4 GB download.zip becomes 200 zips of 20 MB for Discord. It needs no extra program: .7z and .rar are read with the tar that comes with Windows 10 and 11.

**How do I send a big folder on Discord?** Pick *Discord*. Every zip stays under the 20 MB that free accounts may upload, and your friends can open each one on its own.

**Windows says it protected my PC.** The exe is not signed, because a certificate costs money every year. Choose *More info*, then *Run anyway*. Every release is [built by GitHub](.github/workflows/release.yml) from the source you see here, and comes with a SHA-256 checksum.

**Can I open the zips without ZipSplitter?** Yes, with Windows Explorer, 7-Zip or anything else. For a file that was cut, follow the note next to its parts.

**Is it lossless?** Yes. Joining compares the checksum of everything, and stops if a single byte is different.

**What does *Order* do?** *Fewest zips* packs tightest. *Name*, *Date* and *Type* keep that order from zip to zip, which can take a few more.

## How it works

1. It reads the folders and files, lists what is inside archives, and compresses small samples, to tell what will shrink and to show you the plan.
2. Every core compresses files at once. One writer puts each result in the first zip with room for it, big files first.
3. A file that fits nowhere is cut where the zip is full. Each part remembers which file it belongs to and where, so file names do not matter later.
4. The zips are written in a hidden folder, which gets its real name only when all of them are finished.

Want to change something? [CONTRIBUTING.md](CONTRIBUTING.md) gets you started in two minutes.

## License

[Apache 2.0](LICENSE)
