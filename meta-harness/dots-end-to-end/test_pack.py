"""Portable controls. Run with python3 -B -m unittest test_pack."""
import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import pack


class PackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        shutil.copytree(Path(__file__).parent / "example", self.root, dirs_exist_ok=True)
        self.spec = pack.read(self.root / "pack.json")
        self.task = self.spec["tasks"][0]
        self.task["checks"].append(dict(self.task["checks"][1], id="consumer", kind="consumer"))
        del self.task["not_applicable"]["consumer"]
        self.spec["deploy"] = True
        self.save()
        pin = self.task["sha"]
        def proof(name):
            raw = ("synthetic control " + name).encode()
            (self.root / name).write_bytes(raw)
            return dict(task="COUNT", attempt="a1", generation="g1", file=name, sha256=pack.sha(raw), utc="2025-01-01T00:00:00Z", sha=pin)
        self.r = r = dict(attempt="a1", generation="g1", owner="author", sha=pin,
                          ready=True, exclusive=True, claimed=True, expires="2099-01-01T00:00:00Z",
                          accepted=True, ci="PASS", reviewer="reviewer", executor_family="A",
                          reviewer_family="B", target=pin, installed=pin, effect="PASS",
                          deploy_expires="2099-01-01T00:00:00Z", authorized=True, rollback_tested=True, results=[])
        for k in "preflight claim start acceptance ci_log readback recovery runtime".split():
            r[k] = proof(k)
        r["readback"]["source"] = pin
        for c in self.task["checks"]:
            v = proof("log-" + c["id"])
            v.update(id=c["id"], argv=c["argv"], actual=c["expected"], rc=c["rc"],
                     executed=1, skipped=0, sha=self.task["base"] if c["kind"] == "before" else pin)
            r["results"].append(v)
        self.ev = dict(pack_sha256=pack.sha((self.root / "pack.json").read_bytes()),
                       cold=dict(proof("cold"), author="author", reader="reader", fresh_session=True,
                                 model="fixture", questions=[], status="PASS", first_command=self.spec["first_command"], rc=0, actual="count 2"),
                       tasks=dict(COUNT=r))

    def save(self):
        (self.root / "pack.json").write_text(json.dumps(self.spec))

    def run_gate(self, phase):
        (self.root / "receipt.json").write_text(json.dumps(self.ev))
        return pack.check(self.root, phase, task_id="COUNT")

    def test_foreign_proof(self):
        for k in ("start", "claim", "preflight", "runtime", "acceptance", "ci_log"):
            with self.subTest(k=k):
                self.ev["tasks"]["COUNT"] = dict(self.r, **{k: dict(self.r[k], attempt="old")})
                with self.assertRaises(ValueError):
                    self.run_gate("DONE")

    def test_transitive(self):
        self.spec["tasks"].insert(0, dict(self.task, id="PRE"))
        self.task["depends"] = ["PRE"]
        self.save()
        self.ev["pack_sha256"] = pack.sha((self.root / "pack.json").read_bytes())
        self.ev["tasks"]["PRE"] = dict(self.r, results=[], reviewer_family="A")
        with self.assertRaises(ValueError):
            self.run_gate("START")

    def test_alias(self):
        self.spec["deepseek"] = "./PACK.md"
        self.spec["assets"]["./PACK.md"] = self.spec["assets"]["PACK.md"]
        self.save()
        with self.assertRaises(ValueError):
            self.run_gate("PLAN")

    def test_all_phases(self):
        for p in pack.PHASES:
            self.assertEqual(self.run_gate(p), self.ev["pack_sha256"])

    def test_cold(self):
        for delta in (dict(reader="@Author"), dict(questions=["which file?"]), dict(fresh_session=1), dict(first_command="anything")):
            old = self.ev["cold"]
            self.ev["cold"] = dict(old, **delta)
            with self.assertRaises(ValueError):
                self.run_gate("PUBLISH")
            self.ev["cold"] = old

    def test_hold_only_affected_step(self):
        self.r["accepted"] = False
        self.run_gate("VERIFY")
        with self.assertRaises(ValueError):
            self.run_gate("MERGE")

    def test_invalid_transitions(self):
        for phase, delta in [
            ("CLAIM", dict(exclusive=False)), ("DONE", dict(expires="2000-01-01T00:00:00Z")),
            ("DEPLOY", dict(deploy_expires="2000-01-01T00:00:00Z")), ("START", dict(claimed=False)),
            ("START", dict(expires="2001-01-01T00:00:00Z")), ("VERIFY", dict(results=[])),
            ("MERGE", dict(ci="queued")), ("MERGE", dict(reviewer_family="a")),
            ("MERGE", dict(reviewer="author")), ("DEPLOY", dict(rollback_tested=False)),
            ("DONE", dict(installed="c"*40)), ("DONE", dict(effect="NOT_RUN"))]:
            with self.subTest(phase=phase, field=list(delta)):
                self.ev["tasks"]["COUNT"] = dict(self.r, **delta)
                with self.assertRaises(ValueError):
                    self.run_gate(phase)

    def test_result(self):
        old = self.r["results"][0]
        for delta in (dict(rc=True), dict(executed=0), dict(skipped=1), dict(actual="invented"),
                      dict(sha="c"*40), dict(file="../elsewhere"), dict(sha256="0"*64)):
            self.r["results"][0] = dict(old, **delta)
            with self.assertRaises(ValueError):
                self.run_gate("VERIFY")

    def test_evidence_change(self):
        (self.root / "log-after").write_text("changed")
        with self.assertRaises(ValueError):
            self.run_gate("VERIFY")

    def test_schema(self):
        old = copy.deepcopy(self.task)
        for delta in (dict(depends=["COUNT"]), dict(reserve="author"), dict(checks=[]),
                      dict(checks=old["checks"][:-1]), dict(sha="0"*40)):
            self.spec["tasks"][0] = dict(old, **delta)
            self.save()
            with self.assertRaises(ValueError):
                self.run_gate("PLAN")

    def test_stale(self):
        self.spec["window"] = "changed"
        self.save()
        with self.assertRaises(ValueError):
            self.run_gate("CLAIM")

    def test_asset(self):
        (self.root / "replay.py").write_bytes(b"edited")
        with self.assertRaises(ValueError):
            self.run_gate("PLAN")

    def test_example(self):
        for row in self.task["checks"][:3]:
            result = subprocess.run([sys.executable, "-B", str(self.root / "replay.py"), row["kind"]],
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual((result.returncode, result.stdout.strip()), (row["rc"], row["expected"]))

    def test_duplicate(self):
        (self.root / "pack.json").write_text('{"id": 1, "id": 2}')
        with self.assertRaises(ValueError):
            self.run_gate("PLAN")


if __name__ == "__main__":
    unittest.main()
