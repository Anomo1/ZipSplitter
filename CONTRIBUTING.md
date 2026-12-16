# Contributing

Bug reports and ideas are welcome in the [issues](https://github.com/Anomo1/ZipSplitter/issues). For a bigger change, open an issue first so we agree on it before you spend an evening.

## Set up

```
git clone https://github.com/Anomo1/ZipSplitter
cd ZipSplitter
pip install -e .[dev]
python -m zipsplitter
```

## Before a pull request

```
ruff check . && ruff format --check . && mypy && python -m pytest -q
```

The same checks run on Windows, Mac and Linux for every pull request. A fix needs a test that fails without it.

## Where things are

| File | Does |
|---|---|
| `zipsplitter/files.py` | Sizes, paths, reading a folder |
| `zipsplitter/pack.py` | Planning and writing the zips |
| `zipsplitter/join.py` | Putting a set back together |
| `zipsplitter/app.py` | The window |
| `zipsplitter/__main__.py` | The command line |
| `tools/` | Builds the exe and draws the icon |

## Promises a change may not break

- No zip is over the limit.
- Every zip opens in other programs.
- Nothing is left out without saying so.
- Errors, stopping and a full disk leave nothing behind, and nothing existing is overwritten.
- Zips from strangers cannot write outside the new folder.

## Making a release

1. Change `__version__` in `zipsplitter/__init__.py` and add a section to `CHANGELOG.md`.
2. Commit, then `git tag v1.2.3` and `git push --tags`. GitHub builds the exe and publishes it.
