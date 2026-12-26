![Photo Organizer — Preview the plan. Verify every copy.](cover.svg)

[![Tests](https://github.com/merteygi/photo-organizer/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/merteygi/photo-organizer/actions/workflows/tests.yml) ![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-32688e) ![SQLite](https://img.shields.io/badge/Database-SQLite-115e59) [![MIT license](https://img.shields.io/badge/License-MIT-22674d)](LICENSE)

**Build a searchable library from scattered camera rolls.** Photo Organizer reads photo and video metadata, checks duplicates by content and verifies new copies. The originals stay in their source folders.

[Quick start](#quick-start) · [How it works](#how-it-works) · [Albums and tags](#albums-and-tags) · [Privacy](#privacy) · [Tests](#tests)

## Two cameras. Same filename. Different photos.

Both cameras saved a file called `IMG_0042.jpg`. Someone also renamed a copy of the first photo to `sunset.jpg`. Which files should you keep?

Here’s what happened when Photo Organizer processed four generated images.

| Before · Incoming | After · Library | Decision |
|---|---|---|
| `Camera/IMG_0042.jpg` | `2024/2024-07/IMG_0042.jpg` | Use the EXIF capture month. |
| `Phone/IMG_0042.jpg` | `2024/2024-07/IMG_0042_47314665a73a.jpg` | Keep both photos. A short hash suffix prevents a filename collision. |
| `Shared/sunset.jpg` | Already covered by the camera copy | A byte comparison confirmed identical content. |
| `scan.jpg` | `_Review/Unknown Dates/scan.jpg` | Leave the date open for review. |

**First import** · 4 files scanned → 3 distinct files copied → 1 duplicate skipped  
**Same batch, second import** · 3 already present → 0 new copies

The four originals stayed in their source folders.

## Quick start

Run these commands from the repository root in Windows PowerShell. Replace the sample paths with your own. Choose a new or empty destination for your first import. Keep both folders outside the repository and separate from each other.

### 1. Install

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Preview

```powershell
.\.venv\Scripts\python.exe organizer.py --input "D:\Incoming" --output "D:\Library"
```

Open the HTML preview printed in the terminal. Expand a folder to see the proposed filenames, reasons and confidence levels. The companion JSON report lists skipped items by category and records issues.

> [!TIP]
> Leave out `--copy` whenever you want to inspect a plan. Preview writes local reports without adding media to the library.

### 3. Copy and verify

```powershell
.\.venv\Scripts\python.exe organizer.py --input "D:\Incoming" --output "D:\Library" --copy
```

Open **`D:\Library\_System\index.html`** in a browser to search by date, tag, camera, folder or filename. For the next batch, change `--input` and reuse the same `--output`.

<details>
<summary><strong>macOS and Linux setup</strong></summary>

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python organizer.py --input "$HOME/Incoming" --output "$HOME/Library"
```

Append `--copy` after reviewing the preview. Outside Windows, the destination filesystem must support hard links to publish a verified copy. Battery monitoring is available on Windows only.

</details>

## How it works

The importer uses a local SQLite catalogue to track file signatures, hashes, source paths and tag edits across batches. Each run produces a report that records how the destination was chosen.


```mermaid
flowchart TD
    A["Scan selected folders"] --> B["Read metadata and calculate SHA-256"]
    B --> C["Compare matching files byte by byte"]
    C --> D["Choose dates, albums and review folders"]
    D --> E{"Already in the library?"}
    E -->|Yes| F["Reuse the existing copy"]
    E -->|No| G{"Copy requested?"}
    G -->|No| H["Show planned destination"]
    G -->|Yes| I["Write a temporary copy and verify its hash"]
    I -->|Verified| J["Publish file and update SQLite"]
    I -->|Mismatch| K["Stop before publishing"]
    classDef success fill:#dcfce7,stroke:#15803d,color:#14532d
    classDef review fill:#fef3c7,stroke:#b45309,color:#78350f
    class F,J success
    class H,K review
```

**Why compare files twice?** SHA-256 narrows the search to likely duplicates. A byte comparison checks the matching files directly. The organiser also hashes each temporary copy before publishing it. A cropped, edited or recompressed version remains a separate file if its bytes differ.

### Where will a photo go?

| Evidence | Example destination |
|---|---|
| Explicit event or a recognised parent folder named `YYYY-MM - Name` | `2024/2024-07 - Summer trip/` |
| Usable EXIF capture date | `2024/2024-07/` |
| Supported video header date or a date in the filename | Estimated year and month |
| Identical copies with conflicting filename months and no stronger date | `_Review/Conflicting Dates/` |
| No usable date | `_Review/Unknown Dates/` |

The organiser never treats a file’s modification time as its capture date. A video header can reflect an export, and a messaging app’s filename can reflect the day an image was shared.

Two additional rules help keep related media together.

- **Nearby events.** A photo can join a single matching event when the capture day matches and GPS coordinates are within roughly 10 km. Check the preview for inferred matches.
- **Possible Live Photos.** A photo and a MOV with the same base name in the same folder can be grouped together. The filename match alone cannot confirm a pair.

## Albums and tags

Give a single trip its own folder while keeping everyday photos directly in the month folder. Preview this example first, then append `--copy` to import it.

```powershell
.\.venv\Scripts\python.exe organizer.py --input "D:\Trip" --output "D:\Library" --event "2024-07 - Summer trip" --add "Travel,Coast"
```

Add a searchable tag to an existing album without moving the files.

```powershell
.\.venv\Scripts\python.exe organizer.py --output "D:\Library" --tag "2024/2024-07 - Summer trip" --add "Hiking"
```

Use `--remove` to remove a tag. Use `--exclude "Private"` during an import to skip that folder name throughout the input tree. Repeat the flag for additional names.

## Maintaining a library

| Task | What to do |
|---|---|
| Pause a long import | Press **Ctrl+C** once. Wait for the process to finish, then rerun the same command to resume. |
| Check battery status on Windows | Run `organizer.py --battery-check` with the virtual environment’s Python interpreter. |
| Adjust the unplugged cutoff | Append `--pause-at 15` to an import. The default is 20%. Allow time for the current file to finish. |
| Review past runs | Open the JSON reports in `_System/History/`. Keep the entire `_System` directory with the library. |

<details>
<summary><strong>Audit duplicates and quarantine an extra copy</strong></summary>

An audit recalculates library hashes and reports duplicate groups. It leaves the media in place.

```powershell
.\.venv\Scripts\python.exe organizer.py --output "D:\Library" --audit
```

Review the report before choosing a pair. Substitute the exact library-relative paths from your own report in the example below.

```powershell
.\.venv\Scripts\python.exe organizer.py --output "D:\Library" --quarantine "extra.jpg" --keep "2024/2024-07/photo.jpg"
```

Quarantine requires separate, byte-identical copies. It moves the selected extra file into `_System/Quarantine/` and records its original location in `restore.json`.

</details>

> [!IMPORTANT]
> Keep an independent backup. The importer skips unsupported files, documents and Apple metadata sidecars. A successful media import alone cannot establish that every file in an export has been preserved.

## Privacy

Processing runs locally. The SQLite catalogue can contain GPS coordinates, and reports can include full paths, filenames, hashes and tags. Treat the library, reports and terminal output as private.

| Local data | Location |
|---|---|
| Catalogue, search page and import history | `_System/` inside the output library |
| Previews and checkpoints on Windows | `%LOCALAPPDATA%\.photo-organizer` |
| Previews and checkpoints on macOS and Linux | `~/.photo-organizer` by default |

Keep real media, generated reports and screenshots out of commits and public issues. Review changes to tracked files before publishing.

## Tests

[GitHub Actions](.github/workflows/tests.yml) runs the suite on pushes and pull requests. The Linux job checks the minimum supported Python version (3.10). The Windows job uses Python 3.13 and exercises Windows file handling with simulated battery readings.


Run the [test suite](test_organizer.py) with disposable fixtures. No personal photo collection is required.

```powershell
.\.venv\Scripts\python.exe -m unittest -v
```

The tests cover repeat imports, filename collisions, exact duplicates, conflicting dates, video headers, tagging, quarantine, overlapping paths and simulated low battery.

## License

Released under the [MIT License](LICENSE).

### Alternate place names in the search page

The generated `_System/index.html` recognizes selected alternative spellings in existing folders, tags and filenames. Try `Nessebar` for `Nesebar`, `Bükreş` for `Bucharest`, or `Izmir` for `İzmir`. When there are no results, a one-character typo in a supported name may produce a clickable suggestion. Search runs offline. It does not assign locations or change file names, tags or import decisions. Existing pages gain this feature when next regenerated with this version.
