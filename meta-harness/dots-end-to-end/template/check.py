"""Synthetic read-only controls. Run from the skill directory."""
import argparse

p = argparse.ArgumentParser()
p.add_argument("task", choices=("input", "label", "empty", "count"))
p.add_argument("case", choices=("before", "after", "negative"))
a = p.parse_args()
rows = [] if a.case == "negative" else ["A", "A", "B"]
if a.task == "input":
    print("rows=" + str(len(rows)))
elif a.task == "label":
    print("label=" + ("Unique" if rows else "absent"))
elif a.task == "empty":
    print("empty=" + str(int(not rows)))
else:
    n = len(rows) if a.case == "before" else len(set(rows))
    print("unique=" + str(n))
    raise SystemExit(int(n != (2 if rows else 0)))
