#!/usr/bin/env python3
"""ota_manifest.py: each model describes its own packages, and the manifest joins them."""
from pathlib import Path
import hashlib
import json
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ota_manifest import HISTORY, manifest, notes, steps, updates  # noqa: E402

NOTES = """## What's Changed
* feat(dex): record the DeX desktop. by @a in https://github.com/o/r/pull/1
* fix: keep the cover awake by @a in https://github.com/o/r/pull/2
* ci: build models side by side by @a in https://github.com/o/r/pull/3
"""


class ManifestTest(unittest.TestCase):
    def test_models_join_and_a_model_without_packages_is_left_out(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Onigiri_OTA_aaaaaaa.zip").write_bytes(b"one")
            (root / "Onigiri_OTA_bbbbbbb.zip").write_bytes(b"chained")
            (root / "notes.md").write_text(NOTES)
            (root / "previous.json").write_text(json.dumps({"releases": [{"tag": "old"}, {"tag": "new"}]}))
            updates(root / "SM-F731B.updates.json", "SM-F731B",
                    [f"aaaaaaa:{root}/Onigiri_OTA_aaaaaaa.zip", f"bbbbbbb:{root}/Onigiri_OTA_bbbbbbb.zip"])
            updates(root / "SM-F731N.updates.json", "SM-F731N", [])
            manifest(root / "update.json", "new", "ccccccc", root / "notes.md", root / "previous.json",
                     [root / "SM-F731N.updates.json", root / "SM-F731B.updates.json"])
            result = json.loads((root / "update.json").read_text())
        self.assertEqual(result["updates"], {"SM-F731B": {
            "aaaaaaa": {"file": "Onigiri_OTA_aaaaaaa.zip", "size": 3, "sha256": hashlib.sha256(b"one").hexdigest()},
            "bbbbbbb": {"file": "Onigiri_OTA_bbbbbbb.zip", "size": 7, "sha256": hashlib.sha256(b"chained").hexdigest()}}})
        self.assertEqual([release["tag"] for release in result["releases"]], ["new", "old"])
        self.assertEqual(result["releases"][0]["new"], ["Record the DeX desktop"])
        self.assertEqual(result["releases"][0]["fixed"], ["Keep the cover awake"])

    def test_complete_build_stays_on_offer_and_steps_lead_to_it(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "notes.md").write_text(NOTES)
            for name in ("Full.zip.0", "Full.zip.1", "Onigiri_OTA_aaaaaaa.zip", "Onigiri_OTA_ccccccc.zip"):
                (root / name).write_bytes(name.encode())
            updates(root / "SM-F731B.updates.json", "SM-F731B",
                    [f"full:{root}/Full.zip.0", f"full:{root}/Full.zip.1", f"step:aaaaaaa:{root}/Onigiri_OTA_aaaaaaa.zip"])
            (root / "small.json").write_text(json.dumps({"tag": "small", "releases": [], "updates": {"SM-F731B": {"aaaaaaa": {}}}}))
            manifest(root / "big.json", "big", "ccccccc", root / "notes.md", root / "small.json", [root / "SM-F731B.updates.json"])
            self.assertEqual(steps(root / "big.json", "SM-F731B"), ["aaaaaaa"])
            self.assertEqual(steps(root / "big.json", "SM-F731N"), [])
            updates(root / "SM-F731B.updates.json", "SM-F731B", [f"ccccccc:{root}/Onigiri_OTA_ccccccc.zip", f"step:aaaaaaa:{root}/Onigiri_OTA_aaaaaaa.zip"])
            manifest(root / "next.json", "next", "ddddddd", root / "notes.md", root / "big.json",
                     [root / "SM-F731B.updates.json"])
            result = json.loads((root / "next.json").read_text())
        packages = result["updates"]["SM-F731B"]
        self.assertNotIn("step", packages["ccccccc"])
        self.assertEqual(packages["aaaaaaa"]["tag"], "small")
        full = result["full"]["SM-F731B"]
        self.assertEqual((full["tag"], full["version"]), ("big", "ccccccc"))
        self.assertEqual([file["file"] for file in full["files"]], ["Full.zip.0", "Full.zip.1"])

    def test_history_is_capped_and_duplicate_tag_replaced(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "notes.md").write_text("* perf: speed up OTA builds. by @a in https://github.com/o/r/pull/9\n")
            prev = [{"tag": f"2026.10.{i:02d}"} for i in range(1, HISTORY + 5)]
            prev.insert(2, {"tag": "2026.12.01"})
            (root / "previous.json").write_text(json.dumps({"releases": prev}))
            manifest(root / "update.json", "2026.12.01", "deadbee", root / "notes.md", root / "previous.json", [])
            result = json.loads((root / "update.json").read_text())
        self.assertEqual(len(result["releases"]), HISTORY)
        self.assertEqual(result["releases"][0]["tag"], "2026.12.01")
        self.assertEqual(result["releases"][0]["fixed"], ["Speed up OTA builds"])
        self.assertEqual(sum(1 for r in result["releases"] if r["tag"] == "2026.12.01"), 1)

    def test_notes_filters_non_user_pr_kinds(self):
        parsed = notes(
            "* feat!: Big change. by @a in https://github.com/o/r/pull/1\n"
            "* docs: update readme by @a in https://github.com/o/r/pull/2\n"
            "* chore(deps): bump tool by @a in https://github.com/o/r/pull/3\n"
            "* Untyped user feature. by @a in https://github.com/o/r/pull/4\n"
        )
        self.assertEqual(parsed, {"new": ["Big change", "Untyped user feature"], "fixed": []})


if __name__ == "__main__":
    unittest.main()
