# Photo Organizer

Build a searchable local photo and video library from one or more imports. Preview the proposed folders, then copy and verify new media. You can reuse the same output directory for later batches.

## Quick start

Use Python 3.10 or later. These examples use Windows PowerShell. Substitute your own paths and choose a new or empty destination outside the project. Keep the source, destination and repository separate.

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python organizer.py --input "D:\Incoming" --output "D:\Library"
```

Open the HTML preview at the path printed in the terminal. Check the planned albums, date estimates, skipped files and issues. To import, run the command again with the copy flag.

```powershell
python organizer.py --input "D:\Incoming" --output "D:\Library" --copy
```

On macOS or Linux, create a virtual environment using `python3 -m venv .venv`, activate it with `source .venv/bin/activate`, then use local paths. On non-Windows systems the destination filesystem must support hard links for publishing verified copies. Prefer a local disk. Battery monitoring is Windows-only.

## How folders are chosen

- Use `--event "2024-07 - Summer trip"` to assign a whole batch of new files to one event. The importer also recognises immediate source folders named `YYYY-MM - Name`.
- Photos with usable EXIF capture dates normally go to `YYYY/YYYY-MM`. A single matching event on the same day within roughly 10 km can supply an album. Review these inferred matches.
- Compatible videos may use an estimated container date. A MOV and photo with the same stem in one folder may be grouped as a possible Live Photo pair.
- The next fallback is a date in the filename. Different filename months among identical copies go to `_Review/Conflicting Dates`. Missing dates go to `_Review/Unknown Dates`. Modification time is not a capture date.
- Use `--exclude "Private"` to skip a folder name throughout an input tree. Repeat the flag for other names. Select the narrowest appropriate input folder.

## Verification and maintenance

The importer checks SHA-256 matches byte by byte. Different content with the same name receives a distinct filename when needed. A new copy is first written to a temporary file and checked against the source hash before publication. Source files remain in place. Unsupported files, documents and Apple metadata sidecars are skipped. This is a media importer, not a complete backup. Keep independent backups and review errors before considering any cleanup.

Open `_System/index.html` in the output library to search. Keep the entire `_System` directory with the library. It stores the SQLite catalogue, tags, reports and quarantine.

```powershell
python organizer.py --output "D:\Library" --tag "2024/2024-07" --add "Travel,Summer"
python organizer.py --output "D:\Library" --audit
```

An audit recalculates library hashes and reports duplicate groups. Only use quarantine after reviewing the report. It moves one explicitly selected library copy under `_System/Quarantine` and writes restore information. It requires a separate, byte-identical retained file.

```powershell
python organizer.py --output "D:\Library" --quarantine "extra.jpg" --keep "2024/2024-07/photo.jpg"
```

## Progress and privacy

Ctrl+C requests a pause. Repeat the same import command to resume. On Windows, check power with `python organizer.py --battery-check`. The unplugged cutoff defaults to 20 percent. Override it with `--pause-at 15`. A pause request allows the current file to finish, so leave a safety margin.

Preview reports and scan checkpoints are private. Their directory is `%LOCALAPPDATA%\.photo-organizer` on Windows or `~/.photo-organizer` by default elsewhere. Reports may contain absolute paths, hashes and tags. The catalogue may include GPS coordinates. Keep generated files, terminal output, screenshots and real media out of commits and issue reports. The Git ignore rules allow only reviewed project files. Inspect edits to those files before publishing.

## Tests

Run `python -m unittest -v` from the repository root. Tests generate disposable image files and a minimal video container header. They simulate Windows power readings and require no personal media.
