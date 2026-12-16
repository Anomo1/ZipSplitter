# Changelog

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
