"""Local photo manager. Preview by default. See --help for library operations."""

import argparse, hashlib, html, json, os, re, sys, time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from PIL import Image
from pillow_heif import register_heif_opener

register_heif_opener()
PHOTO = set(
    "jpg jpeg jfif heic heif avif png webp bmp gif tif tiff dng cr2 cr3 nef arw raf orf rw2 pef srw jxl".split()
)
VIDEO = set("mov mp4 m4v avi mkv mts m2ts mpg mpeg 3gp webm wmv mod vob".split())
SKIP = {
    ".trashes",
    ".trash",
    ".spotlight-v100",
    ".fseventsd",
    "$recycle.bin",
    "system volume information",
    ".temporaryitems",
    "@eadir",
}
BLOCK = 1024 * 1024
DATE = re.compile(r"(?<!\d)((?:19|20)\d{2})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)")


def text(x):
    if isinstance(x, bytes):
        x = x.decode("utf-8", "replace")
    return str(x or "").replace("\0", "").strip() or None


def guess(name):
    for m in DATE.finditer(name):
        try:
            return datetime(*map(int, m.groups())).date()
        except ValueError:
            pass


def coordinate(gps, k, ref):
    a, b, c = map(float, gps[k])
    sign = text(gps[k - 1])
    v = a + b / 60 + c / 3600
    if sign not in ref or not 0 <= v <= (90 if k == 2 else 180):
        raise ValueError
    return -v if sign == ref[1] else v


def photo(path, r):
    with Image.open(path) as im:
        r.update(width=im.width, height=im.height, image_format=im.format)
        tags = im.getexif()
        r.update(camera_make=text(tags.get(271)), camera_model=text(tags.get(272)))
        ex = tags.get_ifd(34665)
        tag = lambda n: text(ex.get(n) or tags.get(n))
        raw = tag(36867)
        r.update(
            original_raw=raw,
            offset=tag(36881),
            subseconds=tag(37521),
            digitized_raw=tag(36868),
            lens=tag(42036),
            metadata_status="no_original_date",
        )
        if raw:
            try:
                dt = datetime.strptime(
                    raw[:10].replace("-", ":") + raw[10:],
                    "%Y:%m:%d %H:%M:%S" + (".%f" if "." in raw else ""),
                )
                r.update(date_taken=dt, metadata_status="dated")
            except ValueError:
                r["metadata_status"] = "invalid_original_date"
        try:
            gps = tags.get_ifd(34853)
            if gps:
                r.update(
                    latitude=coordinate(gps, 2, "NS"),
                    longitude=coordinate(gps, 4, "EW"),
                )
        except Exception:
            r["gps_error"] = True


def boxes(f, start, end):
    while start + 8 <= end:
        f.seek(start)
        size = int.from_bytes(f.read(4), "big")
        kind = f.read(4)
        if size == 1:
            size = int.from_bytes(f.read(8), "big")
        elif size == 0:
            size = end - start
        if start + size < f.tell() or start + size > end:
            raise ValueError("bad box length")
        yield kind, f.tell(), start + size
        start += size


def video(path, r):
    # Container date can represent editing/export. Keep it separate from EXIF.
    r["metadata_status"] = "video_date_unavailable"
    if r["extension"] not in {"mov", "mp4", "m4v", "3gp"}:
        return
    with path.open("rb") as f:
        for kind, a, b in boxes(f, 0, r["size_bytes"]):
            if kind != b"moov":
                continue
            for key, x, y in boxes(f, a, b):
                if key != b"mvhd" or y - x < 8:
                    continue
                f.seek(x)
                version = f.read(4)[0]
                if version > 1 or y - x < 8 + 4 * version:
                    return
                seconds = int.from_bytes(f.read(4 + 4 * version), "big")
                if seconds:
                    r.update(
                        video_header_time=datetime(1904, 1, 1)
                        + timedelta(seconds=seconds),
                        metadata_status="video_header_date",
                    )
                return


def signature(s):
    return s.st_size, s.st_mtime_ns, s.st_dev, s.st_ino


def unchanged(r):
    if signature(os.stat(r["file_path"])) != r["_sig"]:
        raise OSError("File changed during scan")


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(BLOCK):
            h.update(chunk)
            guard.heartbeat()
    return h.hexdigest()


def identical(a, b):
    unchanged(a)
    unchanged(b)
    if os.path.samefile(a["file_path"], b["file_path"]):
        return "same_file_link"
    with open(a["file_path"], "rb") as f, open(b["file_path"], "rb") as g:
        while True:
            x, y = f.read(BLOCK), g.read(BLOCK)
            guard.heartbeat()
            if x != y:
                return "mismatch"
            if not x:
                break
    unchanged(a)
    unchanged(b)
    return "equal"


def local_walk(root, issues, skipped, library=False):
    pending = [root]
    while pending:
        folder = pending.pop()
        files = []
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        if (
                            entry.name.casefold() in SKIP
                            or (not library and entry.name.casefold() in BLOCKED)
                            or (library and entry.name.casefold() == "_system")
                        ):
                            skipped["excluded"] += 1
                            continue
                        s = entry.stat(follow_symlinks=False)
                        if (
                            stat.S_ISLNK(s.st_mode)
                            or getattr(s, "st_file_attributes", 0) & 1024
                        ):
                            skipped["links_or_reparse_points"] += 1
                            continue
                        if stat.S_ISDIR(s.st_mode):
                            if (
                                not library
                                and (
                                    Path(entry.path) / "_System" / "library.sqlite"
                                ).is_file()
                            ):
                                skipped["other_managed_libraries"] += 1
                                continue
                            pending.append(Path(entry.path))
                        else:
                            files.append(entry.name)
                    except OSError as e:
                        issues.append([entry.path, "stat", str(e)])
        except OSError as e:
            issues.append([str(folder), "walk", str(e)])
        yield folder, files


def inventory(root, issues, skipped, library=False):
    guard.start("Listing folders")
    rows = []
    for folder, files in local_walk(root, issues, skipped, library):
        guard.step()
        for name in sorted(files):
            guard.check()
            p = folder / name
            ext = p.suffix[1:].lower()
            if name.startswith("._"):
                skipped["apple_sidecars"] += 1
                continue
            if ext not in PHOTO | VIDEO:
                skipped["other_files"] += 1
                continue
            try:
                s = p.lstat()
                if not stat.S_ISREG(s.st_mode) or getattr(
                    s, "st_file_attributes", 0
                ) & (1024 | 4096 | 0x40000 | 0x400000):
                    skipped["links_or_offline"] += 1
                    continue
                created = getattr(
                    s, "st_birthtime", s.st_ctime if os.name == "nt" else None
                )
                rows.append(
                    dict(
                        file_path=str(p),
                        file_name=name,
                        folder=folder.relative_to(root).as_posix(),
                        extension=ext,
                        kind="photo" if ext in PHOTO else "video",
                        size_bytes=s.st_size,
                        date_modified_utc=datetime.fromtimestamp(
                            s.st_mtime, timezone.utc
                        ),
                        date_created_utc=(
                            datetime.fromtimestamp(created, timezone.utc)
                            if created
                            else None
                        ),
                        filename_date_guess=guess(p.stem),
                        _sig=signature(s),
                        verification="unverified",
                    )
                )
            except (OSError, ValueError, OverflowError) as e:
                issues.append([str(p), "stat", str(e)])
    return rows


import signal


class Pause(Exception):
    pass


def power_status():
    if os.name != "nt":
        return None
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [
            ("ac", ctypes.c_ubyte),
            ("flag", ctypes.c_ubyte),
            ("percent", ctypes.c_ubyte),
            ("saver", ctypes.c_ubyte),
            ("remaining", ctypes.c_uint32),
            ("full", ctypes.c_uint32),
        ]

    s = Status()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
        raise Pause("Windows battery reading unavailable")
    return s.ac, s.flag, s.percent


def clock(sec):
    m, s = divmod(int(max(0, sec)), 60)
    return f"{m//60:02}:{m%60:02}:{s:02}"


class Guard:
    def __init__(self):
        self.last = -100
        self.message = ""
        self.label = "Starting"
        self.stop = False
        self.limit = 20
        self.session = time.monotonic()

    def heartbeat(self):
        # Continue only the current file while a pause is pending.
        if getattr(self, "pending", None):
            return
        try:
            self.check()
        except Pause as ex:
            self.pending = str(ex)
            print("Pause pending. Finishing the current file...", flush=True)
        if hasattr(self, "last_line") and time.monotonic() - self.last_line >= 3:
            self.show()

    def request(self, *args):
        self.stop = True

    def check(self, force=False):
        if getattr(self, "pending", None):
            raise Pause(self.pending)
        if self.stop:
            raise Pause("Pause requested with Ctrl+C")
        now = time.monotonic()
        if not force and now - self.last < 1:
            return
        self.last = now
        status = power_status()
        if status is None:
            self.message = "Battery monitoring unavailable on this platform"
            return
        ac, flag, pct = status
        self.message = ("AC" if ac == 1 else "Battery") + (
            f" {pct}%" if pct <= 100 else " level unavailable"
        )
        if ac != 1:
            if pct > 100 or flag == 128:
                raise Pause("No reliable battery reading or confirmed AC power")
            if pct <= self.limit or (flag != 255 and flag & 4):
                raise Pause(f"{self.message} (cutoff {self.limit}%)")

    def start(self, label, n=0, size=0):
        self.label = label
        self.i = 0
        self.check(True)
        self.t0 = self.last_line = time.monotonic()
        self.n, self.size = n, size
        self.i = self.done = self.cached = self.saved = 0
        print(f"\n{label} | {self.message}", flush=True)

    def step(self, size=0, cached=False):
        self.i += 1
        self.done += size
        if cached:
            self.saved += size
            self.cached += 1
        self.show()
        self.check()

    def show(self):
        now = time.monotonic()
        if now - self.last_line < 3 and (not self.n or self.i != self.n):
            return
        self.last_line = now
        dt = max(0.001, now - self.t0)
        work = self.done - self.saved if self.size else self.i - self.cached
        remaining = self.size - self.done if self.size else self.n - self.i
        eta = clock(remaining * dt / work) if dt >= 2 and work else "estimating"
        if self.i == self.n:
            eta = "00:00:00"
        speed = f"{work/1e6/dt:.1f} MB/s" if self.size else f"{work/dt:.1f} items/s"
        frac = self.done / self.size if self.size else self.i / max(1, self.n)
        count = f"{self.i:,}/{self.n:,} ({100*frac:.1f}%)" if self.n else f"{self.i:,}"
        if self.cached:
            count += f" | reused {self.cached:,}"
        print(
            f'{self.label} | {count} | {speed} | elapsed {clock(now-self.session)} | stage ETA {eta if self.n else "pending"} | {self.message}',
            flush=True,
        )


guard = Guard()
cache = None


def stamp(r):
    return [r["file_path"], *r["_sig"]]


def cached_scan(r, issues):
    key = encode(stamp(r))
    prev = cache.execute("SELECT data FROM scans WHERE id=?", (key,)).fetchone()
    if prev:
        obj = json.loads(prev[0])
        if obj.get("date_taken"):
            obj["date_taken"] = datetime.fromisoformat(obj["date_taken"])
        if obj.get("video_header_time"):
            obj["video_header_time"] = datetime.fromisoformat(obj["video_header_time"])
        if obj.get("error"):
            issues.append(obj.pop("error"))
        r.update(obj)
        return True
    p = Path(r["file_path"])
    fields = {"extension": r["extension"], "size_bytes": r["size_bytes"]}
    try:
        (photo if r["kind"] == "photo" else video)(p, fields)
    except Exception as e:
        fields["metadata_status"] = "metadata_error"
        fields["error"] = [str(p), "metadata", str(e)]
        issues.append(fields["error"])
    try:
        if not r["size_bytes"]:
            raise ValueError("Empty file")
        unchanged(r)
        h = digest(p)
        unchanged(r)
        fields["sha256"] = h
        cache.execute(
            "INSERT OR REPLACE INTO scans VALUES (?,?)", (key, encode(fields))
        )
        r.update(fields)
    except (OSError, ValueError) as e:
        issues.append([str(p), "hash", str(e)])
    return False


def private_dir():
    return (
        Path(os.environ.get("LOCALAPPDATA") or Path.home()) / ".photo-organizer"
    ).absolute()


def start_cache(src, out, args, action):
    global cache
    location = private_dir()
    require(
        not location.resolve().is_relative_to(src)
        and not location.resolve().is_relative_to(out),
        "Checkpoint location overlaps your folders.",
    )
    ensure_dir(location)
    key = hashlib.sha256(
        encode(
            [str(src), str(out), action, args.add, args.event, sorted(BLOCKED), 2]
        ).encode()
    ).hexdigest()
    filename = location / (key + ".sqlite")
    if regular(filename):
        print(
            "Resuming from local checkpoints. Rechecking file signatures.", flush=True
        )
    cache = sqlite3.connect(filename)
    cache.executescript(
        "CREATE TABLE IF NOT EXISTS scans(id TEXT PRIMARY KEY,data TEXT);"
    )
    return filename


def process(rows, issues):
    hashes = defaultdict(list)
    names = defaultdict(set)
    stems = defaultdict(list)
    total = sum(r["size_bytes"] for r in rows)
    guard.start("Scanning", len(rows), total)
    for i, r in enumerate(rows, 1):
        p = Path(r["file_path"])
        stems[(r["folder"], p.stem.casefold())].append(r)
        reused = cached_scan(r, issues)
        if "sha256" in r:
            hashes[r["sha256"]].append(r)
            names[p.name.casefold()].add(r["sha256"])
        if i % 100 == 0:
            cache.commit()
        guard.step(r["size_bytes"], reused)
    cache.commit()
    for r in rows:
        r["name_has_multiple_hashes"] = len(names[r["file_name"].casefold()]) > 1
    for group in stems.values():
        if any(r["extension"] == "mov" for r in group) and any(
            r["kind"] == "photo" for r in group
        ):
            for r in group:
                r["possible_live_pair"] = True
    groups = [g for g in hashes.values() if len(g) > 1]
    print(f"Comparing {len(groups):,} matching hash groups byte by byte...", flush=True)
    guard.start("Duplicate checks", len(groups))
    for i, g in enumerate(groups, 1):
        try:
            ids = set()
            for r in g:
                unchanged(r)
                ident = r["_sig"][2:]
                if ident[1] and ident in ids:
                    raise ValueError("Possible hard link")
                ids.add(ident)
            for r in g[1:]:
                result = identical(g[0], r)
                guard.check()
                if result != "equal":
                    raise ValueError(result)
            for r in g:
                unchanged(r)
        except (OSError, ValueError) as e:
            for r in g:
                r["verification"] = "review"
            issues.append([g[0]["file_path"], "compare", str(e)])
            guard.step()
            continue
        for r in g:
            r.update(
                verification="byte_identical", duplicate_group=i, group_size=len(g)
            )
        guard.step()
    cache.commit()
    for g in hashes.values():
        if len(g) == 1:
            g[0]["verification"] = "no_hash_match"


BLOCKED = set()


def boundary(p):
    p = Path(os.path.abspath(p))
    if p == p.parent or p.anchor.startswith("\\\\"):
        raise ValueError("Select a local folder, not a drive root or network path.")
    for part in reversed([p, *p.parents]):
        s = part.lstat()
        if stat.S_ISLNK(s.st_mode) or getattr(s, "st_file_attributes", 0) & 1024:
            raise ValueError("Select a real folder without links or junctions.")
    resolved = p.resolve(strict=True)
    return resolved


import math, shutil, stat
from datetime import date


def usable(dt):
    return dt and 1905 <= dt.year <= date.today().year + 1


def near(a, b):
    # Approximate local distance. Reject far-away points before measuring.
    if abs(a[0] - b[0]) > 0.11:
        return False
    return (
        math.hypot(a[0] - b[0], (a[1] - b[1]) * math.cos(math.radians(a[0]))) * 111.2
        <= 10
    )


def classify(root, rows, anchors=()):
    groups = defaultdict(list)
    byday = defaultdict(lambda: defaultdict(set))
    for folder, dt, lat, lon, tags in anchors:
        byday[dt].setdefault((folder, tags), set()).add((lat, lon))
    pairs = defaultdict(list)
    for r in rows:
        path = Path(r["file_path"])
        folder = r["folder"]
        leaf = path.parent.name
        r["album"] = (
            (leaf[:4] + "/" + leaf, "")
            if re.fullmatch(r'\d{4}-(0[1-9]|1[0-2]) - [^<>:"/\\|?*\x00-\x1f]+', leaf)
            and not leaf.endswith((" ", "."))
            else None
        )
        dt = r.get("date_taken")
        gps = (r.get("latitude"), r.get("longitude"))
        r["point"] = gps if None not in gps and gps != (0, 0) else None
        if r["album"] and usable(dt) and r["point"]:
            if dt.strftime("%Y/%Y-%m") == r["album"][0][:12]:
                byday[dt.date()][r["album"]].add(gps)
        if r.get("verification") in ("no_hash_match", "byte_identical"):
            groups[r["sha256"]].append(r)
            pairs[(folder, path.stem.casefold())].append(r)
    selected = []
    for h, copies in sorted(groups.items()):
        r = min(
            copies,
            key=lambda x: (
                not x["album"],
                not x.get("possible_live_pair"),
                x["file_path"],
            ),
        )
        selected.append(r)
        r["originals"] = [a["file_path"] for a in copies]
        r["tags"] = ""
        dt = r.get("date_taken")
        album = r["album"]
        if album:
            r["target"], r["tags"] = album
            r["reason"] = "existing album"
            if usable(dt) and dt.strftime("%Y/%Y-%m") != r["target"][:12]:
                r["reason"] = "existing album, check capture month"
            if len({a["album"] for a in copies if a["album"]}) > 1:
                r["reason"] = "multiple album names, check"
        elif usable(dt):
            candidates = list(
                {
                    event[0]: event
                    for event, points in byday[dt.date()].items()
                    if r["point"] and any(near(r["point"], p) for p in points)
                }.values()
            )
            if len(candidates) == 1:
                r["target"], r["tags"] = candidates[0]
                r["reason"] = "same capture day and within 10 km"
            else:
                r["target"] = dt.strftime("%Y/%Y-%m")
                r["reason"] = "capture date"
        elif usable(r.get("video_header_time")):
            r["target"] = r["video_header_time"].strftime("%Y/%Y-%m")
            r["reason"] = "video header estimate"
        else:
            guesses = {
                a["filename_date_guess"]
                for a in copies
                if usable(a.get("filename_date_guess"))
            }
            months = {d.strftime("%Y/%Y-%m") for d in guesses}
            wa = any(
                re.search(r"(?i)whatsapp|IMG-\d{8}-WA\d+", a["file_name"])
                for a in copies
            )
            if len(months) == 1:
                r["target"] = months.pop()
                r["reason"] = (
                    "WhatsApp filename estimate, possibly shared date"
                    if wa
                    else "filename estimate"
                )
                if len(guesses) > 1:
                    r["reason"] += ", different days in same month"
            elif guesses:
                r.update(
                    target="_Review/Conflicting Dates",
                    reason="filename months disagree",
                )
            else:
                r.update(target="_Review/Unknown Dates", reason="no usable date")
        r["filename_dates"] = sorted(
            {
                a["filename_date_guess"].isoformat()
                for a in copies
                if a.get("filename_date_guess")
            }
        )
        r["capture_time"] = dt.isoformat() if dt else None
        r["confidence"] = (
            "unknown"
            if r["target"].startswith("_Review")
            else (
                "low"
                if "check" in r["reason"] or "WhatsApp" in r["reason"]
                else (
                    "high"
                    if usable(dt) and not r["reason"].startswith("same capture")
                    else "medium"
                )
            )
        )
        r["date_source"] = (
            "event folder"
            if album
            else (
                "EXIF"
                if usable(dt)
                else (
                    "video header"
                    if usable(r.get("video_header_time"))
                    else "filename" if r["filename_dates"] else "none"
                )
            )
        )
    index = {r["sha256"]: r for r in selected}
    for cluster in pairs.values():
        pics = [x for x in cluster if x["kind"] == "photo"]
        movies = [x for x in cluster if x["extension"] == "mov"]
        if len(pics) == len(movies) == 1:
            pic, mov = index[pics[0]["sha256"]], index[movies[0]["sha256"]]
            if pic is pics[0] and mov is movies[0]:
                mov.update(
                    date_source="companion photo",
                    confidence="low",
                    target=pic["target"],
                    tags=pic["tags"],
                    reason="possible Live Photo companion",
                )
    return selected


def regular(p):
    try:
        s = p.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(s.st_mode) or getattr(s, "st_file_attributes", 0) & 1024:
        raise ValueError(f"Unsafe output file: {p}")
    return True


def ensure_dir(p):
    try:
        p.mkdir()
    except FileExistsError:
        pass
    if boundary(p) != p or not p.is_dir():
        raise ValueError(f"Unsafe directory: {p}")


def check_dir(p):
    try:
        p.lstat()
    except FileNotFoundError:
        return False
    if boundary(p) != p or not p.is_dir():
        raise ValueError(f"Unexpected path: {p}")
    return True


import sqlite3, uuid, contextlib, tempfile
from urllib.parse import quote


def require(test, why):
    if not test:
        raise ValueError(why)


def encode(x):
    return json.dumps(x, ensure_ascii=False, default=str)


def save(p, text):
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf8", dir=p.parent, delete=False
    ) as f:
        f.write(text)
    os.replace(f.name, p)


def paths(args):
    src = boundary(args.input) if args.input else None
    if src:
        require(
            not any(x.casefold() in BLOCKED for x in src.parts), "Input is excluded."
        )
        require(
            not any((a / "_System" / "library.sqlite").exists() for a in src.parents),
            "Choose an incoming folder outside managed libraries.",
        )
        require(
            src.is_dir() and not (src / "_System" / "library.sqlite").exists(),
            "Choose a source folder outside a managed archive.",
        )
    p = Path(args.output)
    if not p.is_absolute():
        require(
            src and len(p.parts) == 1 and not p.anchor and p.name != "..",
            "Use a full path or a sibling folder name for imports.",
        )
        p = src.parent / p
    p = Path(os.path.abspath(p))
    require(
        p.parent != p and not p.anchor.startswith(chr(92) * 2),
        "Choose a local folder below a drive root.",
    )
    for part in p.parts[1:]:
        require(
            not part.endswith((" ", "."))
            and (os.name != "nt" or not any(c in part for c in '<>:"|?*')),
            "Invalid or protected output.",
        )
    parent = p
    while parent.parent != parent and not check_dir(parent):
        parent = parent.parent
    out = parent.resolve(strict=True) / p.relative_to(parent)
    if src:
        require(
            not out.is_relative_to(src) and not src.is_relative_to(out),
            "Input and library must not overlap.",
        )
    for a in out.parents:
        require(
            not (a / "_System" / "library.sqlite").exists(), "Do not nest libraries."
        )
    system = out / "_System"
    present = check_dir(out) and any(out.iterdir())
    if present:
        require(
            check_dir(system) and regular(system / "library.sqlite"),
            "Use a new/empty output or a library created by this version.",
        )
    else:
        require(src is not None, "Library does not exist.")
    return src, out, system, present, parent


def open_db(system, present, preview):
    dbfile = system / "library.sqlite"
    if present and preview:
        db = sqlite3.connect(dbfile.as_uri() + "?mode=ro", uri=True)
    else:
        db = sqlite3.connect(":memory:" if preview else dbfile, timeout=1)
    if not present:
        db.executescript("""
        CREATE TABLE files(path TEXT PRIMARY KEY,hash TEXT,signature TEXT,metadata TEXT);
        CREATE TABLE edits(key TEXT PRIMARY KEY,ops TEXT);
        CREATE TABLE history(run TEXT PRIMARY KEY,stamp TEXT,action TEXT,summary TEXT);
        CREATE TABLE sources(hash TEXT,path TEXT,run TEXT,PRIMARY KEY(hash,path));
        PRAGMA user_version=1;
        """)
    require(
        db.execute("pragma user_version").fetchone()[0] == 1,
        "Unexpected database version.",
    )
    if not preview:
        db.execute("BEGIN IMMEDIATE")
    return db


def tokens(s):
    return [t.strip() for t in (s or "").split(",") if t.strip()]


def edited(tags, ops):
    vals = {t.casefold(): t for t in tags if t}
    for t, on in ops.items():
        vals.pop(t.casefold(), None)
        if on:
            vals[t.casefold()] = t
    return list(vals.values())


def tags_for(r, edits):
    folder = str(Path(r["rel"]).parent).replace(os.sep, "/")
    tagset = tokens(r.get("tags")) + [
        r["kind"],
        r.get("camera_model"),
        r.get("extension"),
        r.get("confidence"),
    ]
    leaf = folder.split("/")[-1]
    if " - " in leaf:
        tagset.append(leaf.split(" - ", 1)[1])
    if r.get("latitude") is not None:
        tagset.append("GPS")
    if "WhatsApp" in r.get("reason", ""):
        tagset.append("WhatsApp")
    if r.get("width") and r.get("height"):
        w, h = r["width"], r["height"]
        tagset.append("Landscape" if w > h else "Portrait" if h > w else "Square")
    return edited(
        edited(tagset, edits.get("dir:" + folder, {})),
        edits.get("sha:" + r["sha256"], {}),
    )


FIELDS = "kind extension camera_model camera_make width height latitude longitude capture_time reason confidence date_source tags filename_dates size_bytes".split()


def remember(db, r):
    p = Path(r["file_path"])
    r["_sig"] = signature(p.stat())
    db.execute(
        "INSERT OR REPLACE INTO files VALUES (?,?,?,?)",
        (
            r["rel"],
            r["sha256"],
            encode(r["_sig"]),
            encode({k: r.get(k) for k in FIELDS}),
        ),
    )


def refresh(db, out, issues, force):
    old = {p: (h, s, json.loads(m)) for p, h, s, m in db.execute("SELECT * FROM files")}
    entries = {}
    rows = inventory(out, issues, Counter(), True)
    guard.start("Checking library", len(rows), sum(r["size_bytes"] for r in rows))
    for i, r in enumerate(rows):
        p = Path(r["file_path"])
        key = r["rel"] = p.relative_to(out).as_posix()
        prev = old.get(key)
        reused = not force and prev and encode(r["_sig"]) == prev[1]
        if reused:
            r.update(prev[2], sha256=prev[0])
        else:
            h = digest(p)
            unchanged(r)
            r["sha256"] = h
            if prev and prev[0] == h:
                r.update(prev[2])
            else:
                try:
                    (photo if r["kind"] == "photo" else video)(p, r)
                except Exception as e:
                    issues.append([str(p), "metadata", str(e)])
                r.update(
                    reason="found in library",
                    confidence="unknown",
                    capture_time=str(r.get("date_taken") or ""),
                    tags="",
                    date_source="reindexed",
                )
            if i % 500 == 0:
                print("Indexing library file", i + 1, flush=True)
        entries[key] = r
        guard.step(r["size_bytes"], bool(reused))
    require(
        not any(x[1] != "metadata" for x in issues),
        "Incomplete library scan. Check permissions and rerun.",
    )
    return entries


def anchors(entries):
    for r in entries.values():
        folder = r["rel"].rsplit("/", 1)[0]
        if " - " not in folder or r.get("reason") not in (
            "existing album",
            "explicit event",
            "found in library",
        ):
            continue
        point = (r.get("latitude"), r.get("longitude"))
        if not r.get("capture_time") or None in point or point == (0, 0):
            continue
        dt = date.fromisoformat(r["capture_time"][:10])
        if dt.strftime("%Y/%Y-%m") == folder[:12]:
            yield folder, dt, *point, r.get("tags") or ""


def operations(db, key, add, remove):
    row = db.execute("SELECT ops FROM edits WHERE key=?", (key,)).fetchone()
    ops = json.loads(row[0]) if row else {}
    for value, flag in [(add, True), (remove, False)]:
        for t in tokens(value):
            ops = {k: v for k, v in ops.items() if k.casefold() != t.casefold()}
            ops[t] = flag
    db.execute("INSERT OR REPLACE INTO edits VALUES (?,?)", (key, encode(ops)))


def index_page(system, entries, edits):
    data = []
    for key, r in sorted(entries.items()):
        data.append(
            [
                key,
                ", ".join(tags_for(r, edits)),
                r.get("reason", ""),
                r.get("capture_time") or "",
                quote(key, safe="/"),
            ]
        )
    page = """<!doctype html><meta charset=utf-8><title>Photo library</title><style>body{font:16px/1.5 system-ui;color:#164446;max-width:1050px;margin:4% auto;padding:18px;background:#f6f5ef}input{width:85%;padding:12px;font:inherit}details{background:white;margin:8px 0;padding:14px;overflow-wrap:anywhere}summary{cursor:pointer;font-weight:bold}a{color:#00695c}small{display:block;color:#546256}li{margin:10px}</style>
<h1>Photo library</h1><p>Search by tag, folder, camera, date or filename. All search terms must match. Open a folder below to see files.</p>
<input placeholder="Search by date, tag or camera" id=q><p id=n></p><button id=suggestion hidden></button><main></main><script>
const data=DATAHERE;
const q=document.querySelector('#q'),main=document.querySelector('main');
function norm(s){return s.toLowerCase().normalize('NFD').replace(/[\\u0300-\\u036f]/g,'').replaceAll('ı','i')}
const groups = [
  ['nesebar','nessebar','nessebur','несебър'],
  ['bucharest','bucuresti','bukres'],
  ['izmir','smyrna'], ['istanbul','constantinople'],
  ['amsterdam'], ['the hague','den haag','lahey'],
  ['antwerp','antwerpen','anvers'], ['brussels','bruxelles','brussel','bruksel'],
  ['cologne','koln','koeln'], ['munich','munchen','muenchen','munih'],
  ['vienna','wien','viyana'], ['prague','praha','prag'],
  ['athens','athina','atina'], ['warsaw','warszawa','varsova'],
  ['rome','roma'], ['venice','venezia','venedik'], ['florence','firenze','floransa'],
  ['lisbon','lisboa','lizbon'], ['sofia','sofya','софия'], ['varna','варна'],
  ['brasov'], ['transylvania','transilvania','transilvanya'], ['romania','romanya']
]
function oneEdit(a,b){
  if(Math.abs(a.length-b.length)>1)return false
  if(a.length>b.length)return oneEdit(b,a)
  let i=0
  while(i<a.length&&a[i]===b[i])i++
  if(a.length!==b.length)return a.slice(i)===b.slice(i+1)
  if(i===a.length)return false
  return a.slice(i+1)===b.slice(i+1)||
    (a[i]===b[i+1]&&a[i+1]===b[i]&&a.slice(i+2)===b.slice(i+2))
}
const alternatives=new Map(groups.flatMap(g=>g.map(name=>[name,g])));
const suggestion=document.querySelector('#suggestion');
function lookup(term){return alternatives.get(term)||[term]}
function typo(terms){
  for(const [index,term] of terms.entries()){
    if(term.length<5||alternatives.has(term))continue;
    for(const name of alternatives.keys()){
      if(!oneEdit(term,name))continue;
      const proposal=terms.slice();
      proposal[index]=name;
      const options=proposal.map(lookup);
      if(keys.some(key=>options.every(group=>group.some(t=>key.includes(t)))))return proposal.join(' ');
    }
  }
  return '';
}
const keys=data.map(a=>norm(a.slice(0,4).join(' ')));
function add(e,k,t){let a=document.createElement(k);a.textContent=t;e.append(a);return a}
function show(){main.replaceChildren();let g=new Map(),num=0,terms=norm(q.value).trim().split(/\\s+/);
const options=terms.map(lookup);
data.forEach((a,i)=>{if(!options.every(group=>group.some(t=>keys[i].includes(t))))return;
let f=a[0].split('/').slice(0,-1).join('/')||'.';if(!g.has(f))g.set(f,[]);g.get(f).push(a);num++});
const proposal=num?'':typo(terms);
suggestion.hidden=!proposal;
suggestion.textContent='Try '+proposal;
suggestion.onclick=()=>{q.value=proposal;show();q.focus()};
document.querySelector('#n').textContent=num+(num===1?' file in ':' files in ')+g.size+(g.size===1?' folder':' folders');
for(let [f,rows] of g){let b=add(main,'details','');add(b,'summary',f+' · '+rows.length);
b.ontoggle=()=>{if(!b.open||b.children.length>1)return;
let list=add(b,'ul','');for(let [p,t,r,d,url] of rows){let li=add(list,'li','');add(li,'a',p.split('/').pop()).href='../'+url;add(li,'small',[t,d,r].filter(Boolean).join(' · '))}}}}
q.oninput=show;show()</script>"""
    save(
        system / "index.html",
        page.replace("DATAHERE", encode(data).replace("<", "\\u003c")),
    )


def put(r, dest, out):
    for a in reversed(dest.parents):
        if a != out and a.is_relative_to(out):
            ensure_dir(a)
    require(not regular(dest), "Destination occupied. Rerun to resolve.")
    unchanged(r)
    tmp = dest.with_name("." + uuid.uuid4().hex + ".partial")
    try:
        with tmp.open("xb") as f, open(r["file_path"], "rb") as src:
            while chunk := src.read(BLOCK):
                f.write(chunk)
                guard.heartbeat()
            f.flush()
            os.fsync(f.fileno())
        unchanged(r)
        require(digest(tmp) == r["sha256"], "Checksum failed. No file published.")
        if os.name == "nt":
            os.rename(tmp, dest)
        else:
            os.link(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def import_files(args, src, out, entries, db, issues, run, ancestor):
    skipped = Counter()
    rows = inventory(src, issues, skipped)
    require(rows, "No eligible input media.")
    process(rows, issues)
    guard.start("Classifying")
    selected = classify(src, rows, anchors(entries))
    existing = defaultdict(list)
    for r in entries.values():
        existing[r["sha256"]].append(r)
    used = {k.casefold() for k in entries}
    summary = Counter(
        input_files=len(rows),
        within_batch=sum(len(r["originals"]) - 1 for r in selected),
    )
    event = args.event
    if event:
        require(
            re.fullmatch(r'\d{4}-(0[1-9]|1[0-2]) - [^<>:"/\\|?*\x00-\x1f]+', event)
            and not event.endswith((" ", ".")),
            'Use --event "2024-07 - Summer trip" for a single-event batch.',
        )
    guard.start("Matching library", len(selected))
    for r in selected:
        h = r["sha256"]
        if event:
            r.update(
                target=event[:4] + "/" + event,
                reason="explicit event",
                confidence="manual",
                date_source="explicit event",
                tags="",
            )
        if existing[h]:
            match = next(
                (
                    x
                    for x in existing[h]
                    if identical(x, r) in ("equal", "same_file_link")
                ),
                None,
            )
            require(match, "Cached match changed. Run --audit before retrying.")
            r.update(rel=match["rel"], action="already present")
            summary["already_present"] += 1
        else:
            p = Path(r["file_name"])
            rel = r["target"] + "/" + p.name
            j = 0
            while rel.casefold() in used:
                j += 1
                rel = (
                    r["target"]
                    + "/"
                    + p.stem[:125]
                    + "_"
                    + h[:12]
                    + ("_" + str(j) if j > 1 else "")
                    + p.suffix
                )
            used.add(rel.casefold())
            r.update(rel=rel, action="planned")
            summary["new"] += 1
            summary["bytes"] += r["size_bytes"]
        guard.step()
    cache.commit()
    print("Import:", dict(summary), flush=True)
    if args.copy:
        require(
            shutil.disk_usage(ancestor).free >= summary["bytes"] + 256 * 1024**2,
            "Insufficient space for copies and reports.",
        )
        if args.add and event and summary["new"]:
            operations(db, "dir:" + event[:4] + "/" + event, args.add, None)
        guard.start("Copy and verify", summary["new"], summary["bytes"])
        for i, r in enumerate(selected, 1):
            if r["action"] == "planned":
                dest = out / r["rel"]
                put(r, dest, out)
                r.update(action="verified copy", file_path=str(dest))
                entries[r["rel"]] = r
                remember(db, r)
            for original in r["originals"]:
                db.execute(
                    "INSERT OR IGNORE INTO sources VALUES (?,?,?)",
                    (r["sha256"], original, run),
                )
            if args.add and not event and r["action"] == "verified copy":
                operations(db, "sha:" + r["sha256"], args.add, None)
            if i % 250 == 0:
                db.commit()
                db.execute("BEGIN IMMEDIATE")
                cache.commit()
            if r["action"] == "verified copy":
                guard.step(r["size_bytes"])
            else:
                guard.check()
    return dict(
        source=str(src),
        summary=summary,
        skipped=skipped,
        files=[
            {
                k: r[k]
                for k in (
                    "rel",
                    "sha256",
                    "action",
                    "originals",
                    "reason",
                    "confidence",
                    "tags",
                    "date_source",
                    "filename_dates",
                )
            }
            for r in selected
        ],
    )


def audit(entries):
    groups = defaultdict(list)
    for r in entries.values():
        groups[r["sha256"]].append(r)
    results = []
    guard.start("Auditing", len(groups))
    for h, group in groups.items():
        guard.step()
        if len(group) < 2:
            continue
        status = [identical(group[0], x) for x in group[1:]]
        results.append(
            dict(
                hash=h,
                files=[x["rel"] for x in group],
                status=(
                    "byte-identical"
                    if set(status) == {"equal"}
                    else "check links or changes"
                ),
                size_each=group[0]["size_bytes"],
            )
        )
    print(len(results), "duplicate groups. No files moved.")
    return dict(duplicates=results)


def named(value, entries):
    key = value.replace("\\", "/")
    require(key in entries, "Use an exact library-relative file path from the report.")
    return entries[key]


def quarantine(args, entries, system, run):
    keep = named(args.keep, entries)
    extra = named(args.quarantine, entries)
    require(
        keep["sha256"] == extra["sha256"]
        and keep["size_bytes"]
        and identical(keep, extra) == "equal",
        "Refused: files must be separate, byte-identical copies.",
    )
    src = Path(extra["file_path"])
    folder = system / "Quarantine"
    ensure_dir(folder)
    batch = folder / run
    batch.mkdir()
    dest = batch / src.name
    info = dict(original=extra["rel"], retained=keep["rel"], hash=keep["sha256"])
    save(batch / "restore.json", encode(info))
    require(
        digest(Path(keep["file_path"])) == keep["sha256"]
        and digest(src) == keep["sha256"],
        "File changed. Run audit again.",
    )
    unchanged(keep)
    unchanged(extra)
    src.rename(dest)
    del entries[extra["rel"]]
    print("Quarantined:", dest)
    return info


@contextlib.contextmanager
def lock(system):
    path = system / "run.lock"
    regular(path)
    with path.open("a+b") as f:
        if os.name == "nt":
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main():
    parser = argparse.ArgumentParser(
        description="Preview imports by default. Local paths only. Keep the _System folder with your archive."
    )
    parser.add_argument("--output", required=True, help="Permanent library path")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--input", help="Incoming media directory")
    modes.add_argument(
        "--audit",
        action="store_true",
        help="Rehash library and report exact duplicates",
    )
    modes.add_argument("--tag", help="Exact relative folder or file path")
    modes.add_argument(
        "--quarantine",
        help="Relative path of extra copy to move out of the active collection",
    )
    parser.add_argument("--keep", help="Relative path of verified copy to keep")
    parser.add_argument(
        "--copy", action="store_true", help="Import and verify new media"
    )
    parser.add_argument(
        "--event", help="Assign all new files in a single trip batch to YYYY-MM - Name"
    )
    parser.add_argument(
        "--add", help="Comma-separated tags for new imports, explicit albums, or --tag"
    )
    parser.add_argument("--remove", help="Comma-separated tags for --tag")
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="NAME",
        help="Skip this folder name anywhere in the input. Repeat for multiple names.",
    )
    parser.add_argument(
        "--pause-at",
        type=int,
        default=20,
        help="Pause at this battery percentage while unplugged (default 20)",
    )
    args = parser.parse_args()
    require(1 <= args.pause_at <= 99, "Choose --pause-at between 1 and 99.")
    guard.limit = args.pause_at
    signal.signal(signal.SIGINT, guard.request)
    guard.check(True)
    print(
        f"{guard.message} | unplugged cutoff {guard.limit}% | Ctrl+C requests a clean pause",
        flush=True,
    )
    require(bool(args.quarantine) == bool(args.keep), "Use --quarantine with --keep.")
    require(
        args.input or not (args.event or args.copy),
        "Use --event and --copy only with --input.",
    )
    require(not args.add or args.tag or args.input, "Use --add with --tag or --input.")
    require(not args.remove or args.tag, "Use --remove with --tag.")
    require(not args.tag or args.add or args.remove, "Specify --add or --remove.")
    require(not args.exclude or args.input, "Exclusions require an input.")
    for name in args.exclude:
        require(
            name and "/" not in name and chr(92) not in name,
            "Specify one folder name per --exclude.",
        )
        BLOCKED.add(name.rstrip(" .").casefold())
    src, out, system, present, ancestor = paths(args)
    preview = bool(src and not args.copy)
    action = (
        "preview"
        if preview
        else (
            "import"
            if src
            else "audit" if args.audit else "tags" if args.tag else "quarantine"
        )
    )
    run = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8]
    issues = []
    print("Library:", out, "|", action, flush=True)
    project = Path(__file__).resolve().parent
    base = private_dir()
    for path in [out] + ([src] if src else []):
        for other in (base.resolve(), project):
            require(
                not path.is_relative_to(other) and not other.is_relative_to(path),
                "Keep media separate from source code and local state.",
            )
    require(
        not base.resolve().is_relative_to(project),
        "Keep local state outside the project.",
    )
    if preview:
        ensure_dir(base)
    elif not present:
        for folder in reversed([system, *system.parents]):
            if folder != ancestor and folder.is_relative_to(ancestor):
                ensure_dir(folder)
    global cache
    checkpoint = start_cache(src, out, args, action) if src else None
    finished = False
    try:
        with contextlib.nullcontext() if preview else lock(system):
            with contextlib.closing(open_db(system, present, preview)) as db:
                if not preview:
                    if present:
                        temp = system / ("snapshot-" + run + ".tmp")
                        with contextlib.closing(sqlite3.connect(temp)) as backup:
                            db.rollback()
                            db.backup(backup)
                        os.replace(temp, system / "previous.sqlite")
                        db.execute("BEGIN IMMEDIATE")
                    history = system / "History"
                    ensure_dir(history)
                    db.execute(
                        "INSERT INTO history VALUES (?,?,?,?)",
                        (run, datetime.now().isoformat(), action, "started"),
                    )
                    db.commit()
                    db.execute("BEGIN IMMEDIATE")
                try:
                    entries = refresh(db, out, issues, args.audit) if present else {}
                    if src:
                        result = import_files(
                            args, src, out, entries, db, issues, run, ancestor
                        )
                    elif args.audit:
                        result = audit(entries)
                    elif args.tag:
                        key = args.tag.replace("\\", "/").rstrip("/")
                        if key in entries:
                            editkey = "sha:" + entries[key]["sha256"]
                        else:
                            require(
                                any(k.rsplit("/", 1)[0] == key for k in entries),
                                "Enter a relative album folder or filename.",
                            )
                            editkey = "dir:" + key
                        operations(db, editkey, args.add, args.remove)
                        result = dict(target=key, add=args.add, remove=args.remove)
                    else:
                        result = quarantine(args, entries, system, run)
                except Pause as e:
                    if not preview:
                        db.execute(
                            "UPDATE history SET summary=? WHERE run=?",
                            (encode(dict(paused=str(e), stage=guard.label)), run),
                        )
                        db.commit()
                    raise
                print("Finishing catalogue and reports...", flush=True)
                result.update(run=run, action=action, issues=issues, output=str(out))
                if preview:
                    dest = base / ("Preview_" + run + ".json")
                else:
                    dest = history / (run + "_" + action + ".json")
                    db.execute("DELETE FROM files")
                    for r in entries.values():
                        db.execute(
                            "INSERT INTO files VALUES (?,?,?,?)",
                            (
                                r["rel"],
                                r["sha256"],
                                encode(r["_sig"]),
                                encode({k: r.get(k) for k in FIELDS}),
                            ),
                        )
                    db.execute(
                        "UPDATE history SET summary=? WHERE run=?",
                        (encode(result.get("summary", {"issues": len(issues)})), run),
                    )
                    db.commit()
                    edits = {
                        k: json.loads(v) for k, v in db.execute("SELECT * FROM edits")
                    }
                    save(system / "tag_edits.json", encode(edits))
                    index_page(system, entries, edits)
                    print("Search:", system / "index.html")
                save(dest, encode(result))
                if preview:
                    groups = defaultdict(list)
                    for item in result["files"]:
                        groups[item["rel"].rsplit("/", 1)[0]].append(item)
                    page = "<meta charset=utf-8><title>Import preview</title><style>body{font:16px/1.6 system-ui;max-width:980px;margin:4% auto;color:#164446}details{padding:10px;background:#eff5f3;margin:6px;overflow-wrap:anywhere}input{width:90%;padding:12px}</style><h1>Import preview</h1>"
                    page += (
                        "<p>"
                        + html.escape(str(src))
                        + " → "
                        + html.escape(str(out))
                        + "</p><p>"
                        + html.escape(str(result["summary"]))
                        + "</p>"
                    )
                    page += """<input placeholder="Filter by folder, tag, filename or reason" oninput="for(let e of document.querySelectorAll('details'))e.hidden=!e.textContent.toLowerCase().includes(this.value.toLowerCase())">"""
                    for folder, files in sorted(groups.items()):
                        page += (
                            "<details><summary>"
                            + html.escape(folder)
                            + " · "
                            + str(len(files))
                            + "</summary>"
                        )
                        for item in files:
                            page += (
                                "<div>"
                                + html.escape(
                                    " · ".join(
                                        [
                                            item["rel"].split("/")[-1],
                                            item["action"],
                                            item["reason"],
                                            item["tags"],
                                            item["confidence"],
                                        ]
                                    )
                                )
                                + "</div>"
                            )
                        page += "</details>"
                    save(dest.with_suffix(".html"), page)
                    print("Preview:", dest.with_suffix(".html"))
                print("Report:", dest, "| Issues:", len(issues))
                if any(x[1] != "metadata" for x in issues):
                    sys.exit(1)
        finished = True
    finally:
        if cache is not None:
            cache.commit()
            cache.close()
            cache = None
            if finished:
                checkpoint.unlink(missing_ok=True)
    print("Complete. Elapsed", clock(time.monotonic() - guard.session))


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--battery-check"]:
            guard.check(True)
            print("Power check:", guard.message, "| default Windows cutoff 20%")
        else:
            main()
    except Pause as e:
        print(f"PAUSED | {e} | {guard.label}. No more files being written.", flush=True)
        print(
            "After PowerShell returns, safely eject the SSD. Recharge, reconnect and rerun the same command."
        )
        sys.exit(20)
    except (OSError, ValueError, sqlite3.Error) as e:
        sys.exit(f"Stopped: {e}")
