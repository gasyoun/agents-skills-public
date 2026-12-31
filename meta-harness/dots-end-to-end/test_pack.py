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
        self.spec["training"] = False
        # Isolated test registry, distinct from the two public training entries.
        self.spec["registration"]["html_url"] = self.spec["registration"]["html_url"].replace(
            "example/training", "fixture/testing")
        for name in ("PACK.md", "DEEPSEEK.md", "registry.md"):
            p = self.root / name
            p.write_text(p.read_text().replace("example/training", "fixture/testing"))
            self.spec["assets"][name] = pack.sha(p.read_bytes())
        self.save()
        pin = self.task["sha"]
        def proof(name):
            raw = ("synthetic control " + name).encode()
            (self.root / name).write_bytes(raw)
            return dict(task="COUNT", attempt="a1", generation="g1", file=name, sha256=pack.sha(raw), utc="2025-01-01T00:00:00Z", sha=pin)
        self.r = r = dict(step_id=self.task["step_id"], attempt="a1", generation="g1", owner="author", sha=pin,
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
        self.ev = dict(package_id=self.spec["package_id"], pack_sha256=pack.sha((self.root / "pack.json").read_bytes()),
                       cold=dict(proof("cold"), author="author", reader="reader", fresh_session=True,
                                 model="fixture", questions=[], status="PASS", first_command=self.spec["first_command"], rc=0, actual="count 2"),
                       tasks=dict(COUNT=r))

    def save(self):
        (self.root / "pack.json").write_text(json.dumps(self.spec))

    def run_gate(self, phase):
        (self.root / "receipt.json").write_text(json.dumps(self.ev))
        return pack.check(self.root, phase, task_id="COUNT", registry=self.root / "registry.md")

    def test_reversed_receipts(self):
        later = "2025-01-01T00:00:01Z"
        for phase, field, pattern in (
            ("START", "preflight", "claim before preflight"),
            ("VERIFY", "start", "result before start"),
            ("MERGE", "results", "acceptance before results"),
            ("DONE", "acceptance", "readback before review or CI"),
            ("DONE", "ci_log", "readback before review or CI"),
            ("DONE", "readback", "runtime before readback or recovery"),
            ("DONE", "recovery", "runtime before readback or recovery"),
        ):
            with self.subTest(phase=phase, field=field):
                row = copy.deepcopy(self.r)
                (row[field][-1] if field == "results" else row[field])["utc"] = later
                self.ev["tasks"]["COUNT"] = row
                with self.assertRaisesRegex(ValueError, pattern):
                    self.run_gate(phase)

    def test_ordered_receipts_with_parallel_ci(self):
        for second, field in enumerate(("preflight", "claim", "start", "ci_log",
                                        "results", "acceptance", "readback", "runtime")):
            rows = self.r[field] if field == "results" else [self.r[field]]
            for row in rows:
                row["utc"] = "2025-01-01T00:00:%02dZ" % second
        self.run_gate("DONE")

    def test_foreign_proof(self):
        for k in ("start", "claim", "preflight", "runtime", "acceptance", "ci_log"):
            with self.subTest(k=k):
                self.ev["tasks"]["COUNT"] = dict(self.r, **{k: dict(self.r[k], attempt="old")})
                with self.assertRaises(ValueError):
                    self.run_gate("DONE")

    def test_transitive(self):
        pre_id = self.spec["package_id"] + "-02"
        self.spec["tasks"].insert(0, dict(self.task, id="PRE", step_id=pre_id))
        for name in ("entry", "deepseek"):
            path = self.root / self.spec[name]
            path.write_text(path.read_text() + "- Шаг PRE: " + pre_id + "\n")
            self.spec["assets"][self.spec[name]] = pack.sha(path.read_bytes())
        self.task["depends"] = ["PRE"]
        path = self.root / self.spec["entry"]
        path.write_text(path.read_text(encoding="utf-8") +
                        "### [ ] PRE | author | reviewer | -\n", encoding="utf-8")
        self.spec["assets"][self.spec["entry"]] = pack.sha(path.read_bytes())
        self.save()
        self.ev["pack_sha256"] = pack.sha((self.root / "pack.json").read_bytes())
        pre = copy.deepcopy(self.r)
        for name in "preflight claim start acceptance ci_log readback recovery runtime".split():
            pre[name]["task"] = "PRE"
        for row in pre["results"]:
            row["task"] = "PRE"
        pre["step_id"] = pre_id
        pre["reviewer_family"] = "A"
        self.ev["tasks"]["PRE"] = pre
        self.run_gate("PLAN")
        with self.assertRaisesRegex(ValueError, "review independence"):
            self.run_gate("START")
        pre["reviewer_family"] = "B"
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

    def test_entry_matrix_without_draft(self):
        path = self.root / self.spec["entry"]
        clean = path.read_text(encoding="utf-8")
        heading = "### [ ] COUNT | author | reviewer | -\n"
        fenced = (
            "```md\n" + heading + "```\n",
            "~~~md\n" + heading + "~~~\n",
            "````md\n```\n" + heading + "````\n",
            "~~~md\n```\n" + heading + "~~~\n",
            "  ```md\n" + heading + "  ```\n",
            "```md\n```not-a-close\n" + heading + "```\n",
            "    " + heading,
            "\t" + heading,
            "```md\n<!--\n" + heading + "```\n",
        )
        comments = (
            "<!--\n" + heading + "-->\n",
            "<!-- " + heading.strip() + " -->\n",
            "note <!--\n" + heading + "--> <!--second\n" + heading + "-->\n",
            "<!--\n```md\n-->\n<!--\n" + heading + "-->\n",
            "### [ ] COUNT <!-- | author | reviewer | - -->\n",
        )
        def bind(entry):
            path.write_text(entry, encoding="utf-8")
            self.spec["assets"][self.spec["entry"]] = pack.sha(path.read_bytes())
            self.save()
            self.ev["pack_sha256"] = pack.sha((self.root / "pack.json").read_bytes())

        for bad in (
            "Hash-pinned entry with no task heading.\n",
            clean + heading,
            clean.replace("### [ ] COUNT", "### [ ] OTHER"),
            clean + "### [ ] EXTRA | author | reviewer | -\n",
            *fenced,
            *comments,
        ):
            bind(bad)
            for phase in ("PLAN", "PUBLISH"):
                with self.subTest(phase=phase, entry=bad):
                    with self.assertRaisesRegex(ValueError, "entry/task mismatch"):
                        self.run_gate(phase)
        for example in (*fenced, *comments):
            bind(example + clean)
            for phase in ("PLAN", "PUBLISH"):
                with self.subTest(phase=phase, example=example):
                    self.assertEqual(self.run_gate(phase), self.ev["pack_sha256"])
        inline = clean.replace(heading, heading.rstrip("\n") + " <!-- note -->\n")
        bind(inline + "<!--\n" + heading + "-->\n")
        for phase in ("PLAN", "PUBLISH"):
            self.assertEqual(self.run_gate(phase), self.ev["pack_sha256"])

        noncanonical = (
            ("<pre>\n" + heading + "</pre>\n", "unsupported raw HTML block"),
            ("<div>\n" + heading + "</div>\n", "unsupported raw HTML block"),
            ("<textarea>\n" + heading + "</textarea>\n", "unsupported raw HTML block"),
            ("<![CDATA[\n" + heading + "]]>\n", "unsupported raw HTML block"),
            ("<?xml\n" + heading + "?>\n", "unsupported raw HTML block"),
            ("<div>note</div>\n\n" + clean, "unsupported raw HTML block"),
            ("prefix\u2028" + heading, "unsupported line separator"),
            ("prefix\v" + heading, "unsupported line separator"),
            ("```bad`info\n" + heading, "unsupported backtick fence info"),
        )
        for entry, reason in noncanonical:
            bind(entry)
            for phase in ("PLAN", "PUBLISH"):
                with self.subTest(phase=phase, entry=entry):
                    with self.assertRaisesRegex(ValueError, reason):
                        self.run_gate(phase)
        valid = (
            clean.replace("\n", "\r\n"),
            clean.replace("\n", "\r"),
            "Literal `<pre>` in prose.\n" + clean,
            "```html\n<pre>\n" + heading + "</pre>\n```\n" + clean,
            "<!--\n<div>\n" + heading + "</div>\n-->\n" + clean,
        )
        for entry in valid:
            bind(entry)
            for phase in ("PLAN", "PUBLISH"):
                with self.subTest(phase=phase, entry=entry):
                    self.assertEqual(self.run_gate(phase), self.ev["pack_sha256"])

    def test_flash_entry_order_uses_structural_parser(self):
        root = self.root / "flash"
        shutil.copytree(Path(__file__).parent / "template", root)
        data = pack.read(root / "pack.json")
        entry = root / data["entry"]
        clean = entry.read_text(encoding="utf-8")
        first, second, *_ = [line for line in clean.splitlines()
                             if line.startswith("### [ ] ")]

        def bind(text):
            entry.write_text(text, encoding="utf-8")
            data["assets"][data["entry"]] = pack.sha(entry.read_bytes())
            (root / "pack.json").write_text(json.dumps(data), encoding="utf-8")

        bind(clean)
        pack.plan(root)
        bind("<!--\n" + second + "\n-->\n" + "~~~md\n" + first + "\n~~~\n" + clean)
        pack.plan(root)
        hidden = clean.replace(first, "<!--\n" + first + "\n-->", 1)
        reordered = clean.replace(first, "REORDER_MARK", 1).replace(
            second, first, 1).replace("REORDER_MARK", second, 1)
        for bad in (hidden, reordered):
            bind(bad)
            with self.subTest(entry=bad):
                with self.assertRaisesRegex(ValueError, "entry order mismatch"):
                    pack.plan(root)

    def test_registered_family_and_receipt_required(self):
        with self.assertRaisesRegex(ValueError, "current START"):
            pack.check(self.root, "PUBLISH")
        self.ev["package_id"] = "PKG-20250101-2"
        with self.assertRaisesRegex(ValueError, "receipt package"):
            self.run_gate("PUBLISH")
        self.ev["package_id"] = self.spec["package_id"]
        self.r["step_id"] = self.spec["package_id"] + "-02"
        with self.assertRaisesRegex(ValueError, "receipt step"):
            self.run_gate("CLAIM")

    def test_mismatched_registration(self):
        for field in ("package_id", "package_code", "revision_code", "registration"):
            old = self.spec.pop(field)
            self.save()
            with self.assertRaises(ValueError):
                self.run_gate("PLAN")
            self.spec[field] = old
        self.spec["registration"]["id"] = True
        self.save()
        with self.assertRaises(ValueError):
            self.run_gate("PLAN")

    def test_foreign_or_hidden_id(self):
        for name in ("PACK.md", "DEEPSEEK.md"):
            path = self.root / name
            src = path.read_text()
            head = "- Номер пакета: " + self.spec["package_id"]
            for bad in ("", "<!-- " + head + " -->", "```\n" + head + "\n```",
                        head + "\n" + head, head + "0"):
                path.write_text(src.replace(head, bad))
                self.spec["assets"][name] = pack.sha(path.read_bytes())
                self.save()
                with self.assertRaises(ValueError):
                    self.run_gate("PLAN")
            path.write_text(src)
            self.spec["assets"][name] = pack.sha(path.read_bytes())

    def test_duplicate_stale_or_hidden_registry(self):
        p = self.root / "registry.md"
        table = p.read_text()
        row = table.splitlines()[-1]
        for bad in ("", table+row, table.replace("R01","R02"), table.replace("#issuecomment-1","#issuecomment-2"),
                    table+row.replace("PK-D01","PK-D02"), "```\n"+table+"```", "<!--\n"+table+"-->"):
            p.write_text(bad)
            self.spec["assets"][p.name] = pack.sha(p.read_bytes())
            self.save()
            with self.assertRaises(ValueError):
                self.run_gate("PLAN")

    def test_duplicate(self):
        (self.root / "pack.json").write_text('{"id": 1, "id": 2}')
        with self.assertRaises(ValueError):
            self.run_gate("PLAN")


if __name__ == "__main__":
    unittest.main()
