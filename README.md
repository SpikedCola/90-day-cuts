# 90 Day Cuts

Split *90 Day Fiance* episodes into one episode per couple, and joins all the couple's episodes together. The end result is that you get to watch one couple's whole story without jumping between other storylines.

Tell-All episodes and specials like "S02E10 - 90 Day Live" are not split.

You will need to provide your own copy of the episodes. This repository doesn't contain any videos, only a list of cuts to be made and a script to apply the cuts.

The cuts are frame-accurate, so every clip needs to be re-encoded. The default is x264 CRF 18 with AAC audio and the source's text subtitles re-timed.

Also, note that these cuts have only been tested with the releases specified in each season's README. Other releases may work, or the cuts may not line up.

## Requirements
Python 3.8+ and FFmpeg

## Usage

```bash
# general usage:
python3 cut.py {cuts.json} {source-dir} -o {output-dir}

# eg. 1. check that all files needed by cuts.json are present in the season folder.
python3 cut.py "shows/90 Day Fiance Before the 90 Days/S03/cuts.json" "/path/to/Season 3" --check

# eg. 2. cut the season (CPU by default, specify "--encoder nvenc|qsv|videotoolbox" for hardware-acceleration)
python3 cut.py "shows/90 Day Fiance Before the 90 Days/S03/cuts.json" "/path/to/Season 3" -o "/path/to/output"

# optional: validate one or more cuts.json files.
python3 cut.py --validate shows/*/*/cuts.json
```

### Arguments
| Argument | Required | Description |
|--------|----------|-------------|
| `cuts.json` | Required | cuts.json (with --validate: any number of them) |
| `source-dir` | Required (except with `--validate`) | folder containing episode files |
| `-o`, `--out` | Optional | output folder |
| `--validate` | Optional | validate the cuts.json file only |
| `--check` | Optional | check which episode files were provided against the cut list |
| `--dry-run` | Optional | show what would be encoded, but don't encode anything |
| `-e`, `--episodes` | Optional | only these episodes (S03E02 or E02) |
| `--couples` | Optional | only these couples (key or part of it, e.g. DARCEY) |
| `--no-extras` | Optional | don't make the EXTRAS files |
| `--keep-episodes` | Optional | keep each couple's per-episode clips after its season file is built |
| `--no-season` | Optional | don't build the season files (implies `--keep-episodes`) |
| `--force` | Optional | re-encode everything, even clips that are up to date |
| `--encoder` | Optional | x264 (CPU, default), nvenc (NVIDIA), qsv (Intel), videotoolbox (Mac) |
| `--quality` | Optional | x264 CRF (default 18) / nvenc CQ (20) / qsv (20) / videotoolbox q (65) |
| `--preset` | Optional | x264 preset (default medium) |
| `--gpu` | Optional | GPU index for nvenc |
| `-j`, `--jobs` | Optional | clips encoded at once (default 1) |
| `-h`, `--help` | Optional | show help message and exit |

## cuts.json

```jsonc
{
 "format": 1,
 "show": "90 Day Fiance: Before the 90 Days",
 "season": 3,
 "couples": { "AVERY_and_OMAR": {"title": "Avery & Omar"}, ... },
 "skipped": { "S03E14": "Tell-All part 1" }, // list of episodes deliberately not split
 "episodes": {
  "S03E02": {
   "title": "Pack Your Bags",
   "source": {"file": "90.Day...S03E02...mkv", "size": 6287063124, "duration": 5137.504},
   "cuts": [
    {"start": "0:00:00.000", "end": "0:02:38.700", "label": "COLD_OPEN"},
    {"start": "0:02:38.700", "end": "0:07:34.704", "label": "AVERY_and_OMAR"},
    ...
```

- `cuts` is the episode as a timeline, in order. Times are positions in the **source file**, `H:MM:SS.mmm`.
- A `label` that is a key in `couples` goes into that couple's file. Any other label (`COLD_OPEN`, `COMING_UP`,
  `BUMPER`, `PREVIEW`) goes into `EXTRAS`.
- Footage that does not belong to any cut is left out.