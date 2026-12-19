# Changelog

## 0.3.1 (2026-12-19)

### Fixed
- A link inside an archive was listed twice as left out.

## 0.3.0 (2026-12-19)

### New
- Takes more than folders: single files, several files and folders at once, and archives (.zip, .7z, .rar, .tar, .tar.gz, .tgz, .tar.bz2, .tar.xz, .tar.zst). Drop them in together and they become one set.
- An archive is opened for you: the plan is shown straight from its list of contents, and it is unpacked next to the output only while the zips are made, then removed.
- A zip with one folder inside (Holiday.zip holding Holiday/) gives Holiday, not Holiday/Holiday.
- "Choose files instead" next to the folder picker, and a menu under "Change".
- The command line takes any number of folders, files and archives.

### Safe with archives from strangers
- Names that would climb out of the folder are left out and listed, links inside archives are never followed, passwords are reported, and an archive that unpacks to more than it promised is stopped.

### Notes
- .7z and .rar are read with the tar built into Windows 10 and 11 (bsdtar on Mac and Linux). Old .rar files with non-English names can come out with garbled names.

## 0.2.0 (2026-12-16)

Rewritten from scratch.

### New
- Files bigger than the limit are cut into parts. "Put a set back together" rebuilds the folder and checks every byte.
- Files from downloaded zips keep the Windows warning mark after joining.
- Files are placed by real compressed size, and small files fill the gaps, so zips come out full.
- Uses every processor core. About 13 times faster on a mixed folder.
- New window: drop a folder, presets for email, Discord and Telegram, bars that fill while it works.
- Command line.
- The exe is built by GitHub and published as a release, with a checksum.
- New icon.

### Fixed
- A file bigger than the limit made a zip over the limit.
- A zip that failed was still reported as "Success". Files that cannot be read are now listed.
- One file dated before 1980 lost the whole zip.
- "2 GB" was more than Telegram accepts.
- Existing zips were overwritten without asking, and stopping left a broken zip behind.
- Changing the folder or the exclude list after the preview still zipped the old files.
- Typing an extension like `mp4` under exclude did nothing.
- The window froze while reading a folder.
- Empty folders were lost, and folder links could loop forever.

## 0.1.0 (2025-11-19)

First version.
