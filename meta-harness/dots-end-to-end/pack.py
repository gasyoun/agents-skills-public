"""Offline evidence checks. No network, credentials, dispatch or command execution."""
import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

PHASES = ("PLAN", "PUBLISH", "CLAIM", "START", "VERIFY", "MERGE", "DEPLOY", "DONE")
KINDS = {"before", "after", "negative", "consumer", "derived", "restart"}
PIN = re.compile("[0-9a-f]{40}")


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def unique(rows):
    obj = dict(rows)
    need(len(obj) == len(rows), "duplicate JSON field")
    return obj


def bad_number(value):
    raise ValueError("non-finite number")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique,
                      parse_constant=bad_number, parse_float=bad_number)


def fields(obj, names):
    need(type(obj) is dict, "object required")
    for name in names.split():
        s = obj.get(name)
        need(isinstance(s, str) and s.strip().lstrip("@").casefold() not in
             ("", "?", "-", "none", "n/a", "unknown", "todo", "tbd"), "missing " + name)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def local(root, name):
    p = (root / name).resolve()
    need(not Path(name).is_absolute() and root in p.parents and p.is_file(),
         "missing or out-of-pack file: " + name)
    return p


def key(value):
    return value.strip().lstrip("@").casefold()


def indexed(rows):
    need(isinstance(rows, list) and rows, "empty inventory")
    out = {}
    for row in rows:
        fields(row, "id")
        i = row["id"]
        need(re.fullmatch(r"[A-Za-z0-9_.-]+", i) and i not in out, "invalid/duplicate ID " + i)
        out[i] = row
    return out


PROFILE = "deepseek-flash-v1"


def validate(data, tasks):
    need(data.get("profile") == PROFILE, "Flash profile required")
    fields(data, "model provider beneficiary")
    need(type(data["training"]) is bool, "training must be boolean")
    for t in tasks.values():
        fields(t, "avoid stop recovery pitfall")
        need(type(t["difficulty"]) is int and 1 <= t["difficulty"] <= 10,
                  "difficulty must be 1..10")
        need(type(t["steps"]) is list and t["steps"], "steps required")
        for step in t["steps"]:
            fields({"step": step}, "step")
    # Stable minimum among dependencies that have already appeared in the plan.
    seen = set()
    for i, t in tasks.items():
        ready = (x["difficulty"] for k, x in tasks.items()
                 if k not in seen and set(x["depends"]) <= seen)
        need(t["difficulty"] == min(ready), "easier task available before " + i)
        seen.add(i)


def instant(value):
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def preview(root, state, now):
    data, tasks, digest = plan(root)
    need(data.get("profile") == PROFILE, "Flash profile required")
    need(state["pack_sha256"] == digest, "stale pack")
    need(instant(state["observed"]) <= now < instant(state["expires"]), "stale clock")
    fields(state, "owner model provider")
    need(all(state[k] == data[k] for k in ("model", "provider")), "model mismatch")
    rows = state["tasks"]
    need(type(rows) is dict and set(rows) == set(tasks), "incomplete snapshot")
    active, ready = [], []
    for i, t in tasks.items():
        r = rows[i]
        need(type(r) is dict, "invalid status record")
        need(r["status"] in ("READY", "ACTIVE", "HOLD", "ACCEPTED", "BLOCKED", "UNKNOWN"),
                  "bad status")
        if r["status"] == "ACCEPTED":
            fields(r, "proof")
            need(r["sha"] == t["sha"], "stale acceptance")
            need(all(rows[d]["status"] == "ACCEPTED" for d in t["depends"]), "dependency gap")
        if key(t["owner"]) != key(state["owner"]):
            continue
        if r["status"] in ("ACTIVE", "UNKNOWN"):
            fields(r, "attempt generation")
            active.append(i)
        if (r["status"] == "READY" and r["accessible"] is True and r["free"] is True
                and all(rows[d]["status"] == "ACCEPTED" for d in t["depends"])):
            need("attempt" not in r and "generation" not in r, "unresolved READY attempt")
            ready.append(i)
    need(len(active) <= 1, "ambiguous attempts")
    ready.sort(key=lambda i: tasks[i]["difficulty"])
    result = dict(pack_sha256=digest, training=data["training"], dispatch=False)
    if active:
        i = active[0]
        r = rows[i]
        return dict(result, action="RECONCILE", id=i, attempt=r["attempt"], generation=r["generation"])
    if state["released"] is not True or not ready:
        return dict(result, action="HOLD", reason="release or eligible work missing")
    i = ready.pop(0)
    return dict(result, action="PREVIEW", task=tasks[i], reserves=ready[:2],
                shortage=max(0, 2-len(ready)), brief=data["deepseek"],
                constraints={k: data[k] for k in ("permissions", "cost_limit", "stop", "environment")})


def entry_task_ids(raw):
    """Read canonical task headings outside code fences and HTML comments."""
    text = raw.decode("utf-8")
    need(not re.search(r"[\v\f\x1c-\x1e\x85\u2028\u2029]", text),
         "unsupported line separator in entry")
    fence = None
    comment = False
    ids = []
    for line in re.split(r"\r\n?|\n", text):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence is not None:
            if (marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence)
                    and not marker[2].strip()):
                fence = None
            continue
        if not comment and marker:
            need(marker[1][0] != "`" or "`" not in marker[2],
                 "unsupported backtick fence info in entry")
            fence = marker[1]
            continue
        if not comment and line.startswith(("    ", "\t")):
            continue
        visible = "" if comment else line.split("<!--", 1)[0]
        need(not re.match(r"^ {0,3}<(?:/?[A-Za-z][A-Za-z0-9-]*(?:[ \t/>]|$)|[!?])",
                          visible), "unsupported raw HTML block in entry; use fenced text")
        for token in re.findall(r"<!--|-->", line):
            if token == "<!--" and not comment:
                comment = True
            elif token == "-->" and comment:
                comment = False
        heading = re.match(r"^### \[ \] ([^ |]+) \|", visible)
        if heading:
            ids.append(heading[1])
    return ids


def plan(root, draft=None):
    source = root / "pack.json"
    data = read(source)
    fields(data, "source goal baseline window target environment permissions cost_limit "
           "entry deepseek preflight rollback stop prevention first_command first_expected")
    need(type(data["schema"]) is int and data["schema"] == 1, "unknown schema")
    need(type(data["deploy"]) is bool, "deploy must be boolean")
    assets = data["assets"]
    need(isinstance(assets, dict) and assets, "assets required")
    need(len({data["entry"], data["deepseek"]}) == 2, "missing cold-start brief")
    for name, digest in assets.items():
        need(local(root, name).stat().st_size > 0 and sha(local(root, name).read_bytes()) == digest, "changed asset " + name)
    need(assets[data["entry"]] != assets[data["deepseek"]], "brief duplicates entry")
    for name in ("entry", "deepseek", "preflight", "rollback"):
        need(data[name] in assets, "unbound " + name)
    tasks = indexed(data["tasks"])
    raw = local(root, data["entry"]).read_bytes()
    if draft is not None:
        need(draft.read_bytes() == raw, "different draft")
    ids = entry_task_ids(raw)
    if data.get("profile") == PROFILE:
        need(ids == list(tasks), "entry order mismatch")
    else:
        need(len(ids) == len(tasks) and set(ids) == set(tasks), "entry/task mismatch")
    prior = set()
    for ident, task in tasks.items():
        fields(task, "owner reviewer reserve repo sha base scope outcome resume")
        for name in ("sha", "base"):
            need(PIN.fullmatch(task[name]) and int(task[name], 16), "bad source pin")
        need(len({key(task[n]) for n in ("owner", "reviewer", "reserve")}) == 3,
             "independent reviewer and reserve required")
        deps = task["depends"]
        need(isinstance(deps, list) and len(set(deps)) == len(deps) and set(deps) <= prior,
             "missing, cyclic or unordered dependency: " + ident)
        checks = indexed(task["checks"])
        kinds = set()
        for row in checks.values():
            fields(row, "kind expected fixture cwd")
            need(row["fixture"] in assets, "unbound fixture")
            need(type(row["rc"]) is int and 0 <= row["rc"] <= 255, "bad rc")
            need(isinstance(row["argv"], list) and row["argv"] and all(
                type(a) is str and a.strip() for a in row["argv"]), "missing argv")
            kinds.add(row["kind"])
        need(kinds <= KINDS, "unknown check type")
        waived = task["not_applicable"]
        need(isinstance(waived, dict) and set(waived) == KINDS - kinds and
             not set(waived) & {"negative", "after"}, "incomplete check matrix " + ident)
        if data["deploy"]:
            need("consumer" in kinds, "consumer check required for deployment")
        for name in waived:
            fields(waived, name)
            need(len(waived[name].strip()) >= 16, "explain omission " + name)
        prior.add(ident)
    if "profile" in data:
        validate(data, tasks)
    return data, tasks, sha(source.read_bytes())


def check(root, phase, receipt=None, task_id=None, draft=None):
    need(phase in PHASES, "bad phase")
    data, tasks, digest = plan(root, draft)
    if phase == "PLAN":
        return digest
    need(data.get("training") is not True, "training preview only")
    ev = read(receipt or root / "receipt.json")
    need(ev["pack_sha256"] == digest, "stale pack")
    def proof(row):
        fields(row, "file sha256 utc")
        p = local(root, row["file"])
        need(p.stat().st_size and sha(p.read_bytes()) == row["sha256"], "bad evidence")
        stamp = datetime.strptime(row["utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        need(stamp <= datetime.now(timezone.utc), "future evidence")
    cold = ev["cold"]
    fields(cold, "author reader model first_command")
    need(key(cold["author"]) != key(cold["reader"]) and cold["fresh_session"] is True
         and cold["questions"] == [] and cold["status"] == "PASS", "cold start missing")
    need(cold["first_command"] == data["first_command"] and cold["rc"] == 0
         and type(cold["rc"]) is int and cold["actual"] == data["first_expected"],
         "first command or observation mismatch")
    proof(cold)
    if data.get("profile") == PROFILE:
        need(cold["model"] == data["model"] and cold["provider"] == data["provider"],
             "cold model or provider mismatch")
    if phase == "PUBLISH":
        return digest
    need(task_id in tasks, "select a task with --task")
    if data.get("profile") == PROFILE:
        for k in ("model", "provider"):
            need(ev["tasks"][task_id][k] == data[k], "wrong execution " + k)
    needed = {task_id}
    for i in reversed(tasks):
        if i in needed:
            needed.update(tasks[i]["depends"])
    for i in tasks:
        if i in needed:
            validate_step(tasks[i], ev["tasks"][i], phase if i == task_id else "MERGE",
                          data["deploy"], proof)
    return digest


def validate_step(t, r, phase, deploy, evidence):
    fields(r, "attempt generation")
    need(r["sha"] == t["sha"] and r["owner"] == t["owner"], "stale task/owner")
    need(r["ready"] is True and r["exclusive"] is True, "preflight or scope")

    def proof(row, expected=None):
        need(row["task"] == t["id"] and row["sha"] == (expected or t["sha"])
             and row["attempt"] == r["attempt"] and row["generation"] == r["generation"],
             "wrong task, attempt, generation or SHA")
        evidence(row)

    def utc(value):
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    expiry = utc(r["expires"])
    proof(r["preflight"])
    if phase in ("CLAIM", "START"):
        need(expiry > datetime.now(timezone.utc), "expired authority")
        if phase == "START":
            need(r["claimed"] is True, "no claim")
            proof(r["claim"])
            need(utc(r["preflight"]["utc"]) <= utc(r["claim"]["utc"]),
                 "claim before preflight")
        return
    need(r["claimed"] is True, "missing claim")
    proof(r["claim"])
    proof(r["start"])
    need(utc(r["preflight"]["utc"]) <= utc(r["claim"]["utc"]) <= utc(r["start"]["utc"]) < expiry,
         "start outside authority")
    checks, results = indexed(t["checks"]), indexed(r["results"])
    need(set(checks) == set(results), "missing or unexpected results")
    for i, c in checks.items():
        v = results[i]
        pin = t["base"] if c["kind"] == "before" else t["sha"]
        need(v["sha"] == pin and v["argv"] == c["argv"] and type(v["rc"]) is int
             and v["rc"] == c["rc"] and v["actual"] == c["expected"]
             and type(v["executed"]) is int and v["executed"] > 0
             and type(v["skipped"]) is int and v["skipped"] == 0, "failed " + i)
        proof(v, pin)
        need(utc(v["utc"]) >= utc(r["start"]["utc"]), "result before start")
    if phase == "VERIFY":
        return  # delivered for independent review, not accepted
    fields(r, "reviewer executor_family reviewer_family")
    need(r["reviewer"] in (t["reviewer"], t["reserve"]) and
         key(r["executor_family"]) != key(r["reviewer_family"]), "review independence")
    need(r["accepted"] is True and r["ci"] == "PASS", "review or CI pending")
    need(r["acceptance"]["sha"] == t["sha"] and r["ci_log"]["sha"] == t["sha"],
         "stale review or CI")
    proof(r["acceptance"])
    proof(r["ci_log"])
    reviewed = utc(r["acceptance"]["utc"])
    need(reviewed >= max(utc(v["utc"]) for v in results.values()),
         "acceptance before results")
    if phase == "MERGE":
        return
    fields(r, "target")
    need(PIN.fullmatch(r["target"]) and int(r["target"], 16), "unknown target")
    need(r["readback"]["sha"] == r["target"] and r["readback"]["source"] == t["sha"],
         "target readback")
    proof(r["readback"], r["target"])
    observed = utc(r["readback"]["utc"])
    need(observed >= max(reviewed, utc(r["ci_log"]["utc"])),
         "readback before review or CI")
    if deploy:
        need(r["authorized"] is True and r["rollback_tested"] is True, "deployment held")
        proof(r["recovery"], r["target"])
        until = utc(r["deploy_expires"])
        if phase == "DEPLOY":
            need(datetime.now(timezone.utc) < until, "expired deploy authority")
        if phase == "DONE":
            need(r["installed"] == r["target"] and r["effect"] == "PASS" and r["runtime"]["sha"] == r["target"], "target mismatch")
            proof(r["runtime"], r["target"])
            need(utc(r["runtime"]["utc"]) >= max(observed, utc(r["recovery"]["utc"])),
                 "runtime before readback or recovery")
            need(utc(r["runtime"]["utc"]) < until, "deployment outside authority")
    else:
        need(phase != "DEPLOY", "no deployment in scope")
    return


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("phase", choices=PHASES)
    p.add_argument("--receipt", type=Path)
    p.add_argument("--task")
    p.add_argument("--draft", type=Path)
    p.add_argument("--snapshot", type=Path, help="PLAN only: preview one Flash card without dispatch")
    a = p.parse_args()
    try:
        if a.snapshot:
            need(a.phase == "PLAN" and not (a.draft or a.receipt or a.task), "snapshot needs PLAN alone")
            result = preview(a.root.resolve(), read(a.snapshot), datetime.now(timezone.utc))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["action"] == "PREVIEW" else 2
        digest = check(a.root.resolve(), a.phase, a.receipt, a.task, a.draft)
    except (ValueError, OSError, KeyError, TypeError, RecursionError, RuntimeError) as e:
        print("INCOMPLETE:", e, file=sys.stderr)
        return 2
    print("CONSISTENT_ONLY", a.phase, digest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
