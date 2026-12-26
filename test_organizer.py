"""Integration tests with temporary generated fixtures, no personal media."""

import json
import shutil
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import organizer


class OrganizerTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.src = self.root / "incoming"
        self.src.mkdir()
        self.out = self.root / "library"

    def cli(self, *args, ok=True):
        # Mock AC power even on laptops with a low charge.
        runner = "import organizer as o; o.power_status=lambda:(1,0,100); o.main()"
        r = subprocess.run(
            [sys.executable, "-c", runner, "--output", str(self.out), *map(str, args)],
            cwd=Path(__file__).resolve().parent,
            env={**os.environ, "LOCALAPPDATA": str(self.root)},
            text=True,
            capture_output=True,
        )
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
        return r.stdout

    def report(self, kind="import"):
        folder = self.out / "_System" / "History"
        path = next(folder.glob("*_" + kind + ".json"))
        return json.loads(path.read_text(encoding="utf-8"))

    def test_conflict_and_event(self):
        image = self.src / "20210301.jpg"
        Image.new("RGB", (16, 16)).save(image)
        (self.src / "20210401.jpg").write_bytes(image.read_bytes())
        album = self.src / "2022-05 - Example"
        album.mkdir()
        Image.new("RGB", (10, 10)).save(album / "photo.jpg")
        self.cli("--input", self.src, "--copy")
        self.assertEqual(
            len(list((self.out / "_Review/Conflicting Dates").glob("*.jpg"))), 1
        )
        self.assertTrue((self.out / "2022/2022-05 - Example/photo.jpg").exists())

    def test_import(self):
        for i in [1, 2]:
            folder = self.src / str(i)
            folder.mkdir()
            ex = Image.Exif()
            ex[34665] = {36867: "2020:03:04 01:02:03"}
            Image.new("RGB", (16, 12), (90 * i, 10, 20)).save(
                folder / "same.jpg", exif=ex
            )
        raw = (self.src / "1" / "same.jpg").read_bytes()
        (self.src / "other.jpg").write_bytes(raw)
        (self.src / "._same.jpg").write_bytes(bytes(4096))
        (self.src / "notes.txt").write_text("ignored")
        (self.src / "private").mkdir()
        Image.new("RGB", (10, 10)).save(self.src / "private" / "test.jpg")
        args = ["--input", self.src, "--exclude", "private"]
        self.cli(*args)
        self.assertFalse(self.out.exists())
        self.assertTrue(list((self.root / ".photo-organizer").glob("Preview_*.html")))
        self.cli(*args, "--copy")
        files = list((self.out / "2020/2020-03").glob("*.jpg"))
        self.assertEqual(len(files), 2)
        self.assertEqual(self.report()["summary"]["within_batch"], 1)
        self.assertEqual(self.report()["summary"]["input_files"], 3)
        self.assertIn("already_present", self.cli(*args, "--copy"))
        self.assertEqual((self.src / "1" / "same.jpg").read_bytes(), raw)
        self.cli("--tag", "2020/2020-03", "--add", "Example")
        self.assertIn(
            "Example", (self.out / "_System/index.html").read_text(encoding="utf-8")
        )
        extra = self.out / "extra.jpg"
        extra.write_bytes(raw)
        self.cli("--audit")
        self.assertEqual(len(self.report("audit")["duplicates"]), 1)
        keep = next(p for p in files if p.read_bytes() == raw)
        self.cli("--quarantine", "extra.jpg", "--keep", keep.relative_to(self.out))
        self.assertTrue(keep.exists())
        self.assertFalse(extra.exists())
        self.assertEqual(
            next((self.out / "_System/Quarantine").rglob("extra.jpg")).read_bytes(), raw
        )

    def test_dates(self):
        def box(kind, data):
            return struct.pack(">I4s", len(data) + 8, kind) + data

        (self.src / "clip.mov").write_bytes(
            box(b"moov", box(b"mvhd", struct.pack(">II", 0, 3660681600)))
        )
        Image.new("RGB", (11, 9)).save(self.src / "IMG_20190203.jpg")
        Image.new("RGB", (12, 9)).save(self.src / "unknown.jpg")
        self.cli("--input", self.src, "--copy")
        self.assertEqual(self.report()["issues"], [])
        self.assertTrue((self.out / "2020/2020-01/clip.mov").exists())
        self.assertTrue((self.out / "2019/2019-02/IMG_20190203.jpg").exists())
        self.assertTrue((self.out / "_Review/Unknown Dates/unknown.jpg").exists())

    def test_nested(self):
        self.out = self.src / "nested"
        self.cli("--input", self.src, "--copy", ok=False)
        self.assertFalse(self.out.exists())

    def test_power(self):
        with patch.object(organizer, "power_status", return_value=(0, 0, 15)):
            with self.assertRaises(organizer.Pause):
                organizer.Guard().check(True)

    @unittest.skipUnless(shutil.which("node"), "Requires Node.js for the generated page")
    def test_place_search(self):
        names = ["Nesebar", "Bucharest", "İzmir", "Amsterdam"]
        entries = {}
        for name in names:
            key = "2024/" + name + "/test.jpg"
            entries[key] = dict(rel=key, kind="photo", sha256=name)
        organizer.index_page(self.root, entries, {})
        page = (self.root / "index.html").read_text(encoding="utf8")
        script = page.split("<script>")[1].split("</script>")[0]
        setup = """
const stub=()=>({append(){}, replaceChildren(){}, focus(){}});
const fields={'#q':{value:'',focus(){}},main:stub(),'#n':stub(),'#suggestion':stub()};
const document={querySelector:q=>fields[q],createElement:stub};
"""
        checks = """
for (const term of ['Nessebar','Bükreş','București','Izmir','Amsterdam 2024']){
  q.value=term;show();
  if(!fields['#n'].textContent.startsWith('1 file in 1 folder'))throw Error(term);
}
q.value='Amsterdm';show();
if(suggestion.hidden || q.value!=='Amsterdm')throw Error('Missing opt-in correction');
suggestion.onclick();
if(q.value!=='amsterdam'||!suggestion.hidden)throw Error('Correction failed');
q.value='Nessebar 1995';show();
if(!fields['#n'].textContent.startsWith('0 files'))throw Error('Lost filter');
"""
        subprocess.run(["node", "-"], input=(setup + script + checks).encode(), check=True)
