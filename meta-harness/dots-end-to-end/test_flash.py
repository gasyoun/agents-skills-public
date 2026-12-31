"""Synthetic unit and CLI controls. No external actions."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pack

HERE = Path(__file__).resolve().parent


class FlashTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        shutil.copytree(HERE / "template", self.root, dirs_exist_ok=True)
        self.data = pack.read(self.root / "pack.json")
        self.s = pack.read(self.root / "snapshot.example.json")
        self.rows = self.s["tasks"]

    def view(self):
        return pack.preview(self.root, self.s, pack.instant("2026-01-02T00:00:00Z"))

    def save(self):
        p = self.root / "pack.json"
        p.write_text(json.dumps(self.data), encoding="utf-8")
        self.s["pack_sha256"] = pack.sha(p.read_bytes())

    def test_preview(self):
        v = self.view()
        self.assertEqual((v["task"]["id"], v["reserves"], v["shortage"]),
                         ("INPUT", ["LABEL", "EMPTY"], 0))
        self.assertFalse(v["dispatch"])

    def test_block_and_dependencies(self):
        self.rows["INPUT"]["status"] = "HOLD"
        self.rows["LABEL"]["accessible"] = False
        v = self.view()
        self.assertEqual((v["task"]["id"], v["shortage"]), ("EMPTY", 2))
        self.rows["EMPTY"]["free"] = False
        self.assertEqual(self.view()["action"], "HOLD")
        self.rows["INPUT"].update(status="ACCEPTED", proof="test", sha="a"*40)
        self.assertEqual(self.view()["task"]["id"], "COUNT")
        self.rows["INPUT"]["sha"] = "b"*40
        with self.assertRaisesRegex(ValueError, "stale acceptance"):
            self.view()

    def test_release_and_attempt(self):
        self.s["released"] = False
        self.assertEqual(self.view()["action"], "HOLD")
        for status in ("ACTIVE", "UNKNOWN"):
            self.rows["EMPTY"].update(status=status, attempt="a1", generation="g1")
            v = self.view()
            self.assertEqual((v["action"], v["attempt"]), ("RECONCILE", "a1"))
        self.rows["INPUT"].update(status="ACTIVE", attempt="a2", generation="g2")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.view()

    def test_stale_inputs(self):
        for field, value in [("model", "fallback"), ("provider", "other"),
                             ("pack_sha256", "old"), ("expires", "2026-01-02T00:00:00Z"),
                             ("observed", "2026-01-03T00:00:00Z")]:
            old = self.s[field]
            self.s[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.view()
            self.s[field] = old
        self.rows.pop("INPUT")
        with self.assertRaises(ValueError):
            self.view()

    def test_order_and_bounds(self):
        for bad in (True, 0, 11, 4):
            self.data["tasks"][0]["difficulty"] = bad
            self.save()
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.view()

    def test_foreign_snapshot_and_duplicate_steps(self):
        self.s["package_id"] = "PKG-20250101-1"
        with self.assertRaisesRegex(ValueError, "snapshot package"):
            self.view()
        self.s["package_id"] = self.data["package_id"]
        self.data["tasks"][1]["step_id"] = self.data["tasks"][0]["step_id"]
        self.save()
        with self.assertRaisesRegex(ValueError, "step mismatch"):
            self.view()

    def test_missing_steps(self):
        self.data["tasks"][0]["steps"] = []
        self.save()
        with self.assertRaises(ValueError):
            self.view()

    def test_draft(self):
        p = self.root / "PACK.md"
        p.write_text(p.read_text(encoding="utf-8").replace("[ ] INPUT", "[ ] EXTRA"), encoding="utf-8")
        self.data["assets"]["PACK.md"] = pack.sha(p.read_bytes())
        self.save()
        with self.assertRaisesRegex(ValueError, "order mismatch"):
            self.view()

    def test_training(self):
        for phase in pack.PHASES[1:]:
            with self.assertRaisesRegex(ValueError, "training"):
                pack.check(self.root, phase)

    def test_cli(self):
        cmd = [sys.executable, "-B", str(HERE/"pack.py"), str(self.root)]
        for phase, rc in [("PLAN", 0), ("START", 2)]:
            v = subprocess.run(cmd + [phase, "--snapshot", str(self.root/"snapshot.example.json")],
                               capture_output=True, text=True)
            self.assertEqual(v.returncode, rc, v.stderr)
            if not rc:
                self.assertEqual(json.loads(v.stdout)["task"]["id"], "INPUT")

    def test_fixed_examples(self):
        # Only this fixed synthetic script is run. Do not execute argv from input packs.
        expected = {"INPUT": "input", "LABEL": "label", "EMPTY": "empty", "COUNT": "count"}
        for t in self.data["tasks"]:
            for c in t["checks"]:
                self.assertIn(c["kind"], ("before", "after", "negative"))
                args = ["-B", "template/check.py", expected[t["id"]], c["kind"]]
                self.assertEqual(c["argv"], ["python3"] + args)
                v = subprocess.run([sys.executable] + args, cwd=HERE, capture_output=True, text=True)
                self.assertEqual((v.stdout.strip(), v.returncode), (c["expected"], c["rc"]))
