"""Standalone sample. Only synthetic local data, no writes."""
import argparse

parser = argparse.ArgumentParser()
parser.add_argument("case", choices=("before", "after", "negative"))
case = parser.parse_args().case
events = [] if case == "negative" else ["A", "A", "B"]
actual = len(events) if case == "before" else len(set(events))
print("count", actual)
raise SystemExit(int(actual != (0 if case == "negative" else 2)))
