"""One GitHub issue comment per package. Offline, no write or dispatch."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re

URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/"
                 r"(?:issues|pull)/[1-9][0-9]*#issuecomment-([1-9][0-9]*)")
LABELS = ("Номер пакета", "Регистрация", "Создан UTC", "Код семейства", "Редакция")
NN = r"(?:0[1-9]|[1-9][0-9]+)"
FAMILY = re.compile(r"PK-D" + NN + r"-([0-9]{8})-" + NN)
HEADER = "| Код семейства | Привязка | Текущая редакция и листы | История |"
ALIAS = r"[A-Za-z0-9_.-]+"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def derive(url, created):
    require(isinstance(url, str) and isinstance(created, str), "missing registration")
    match = URL.fullmatch(url)
    require(match and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", created),
            "expected GitHub issue comment and created_at UTC")
    datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ")
    return "PKG-" + created[:10].replace("-", "") + "-" + match[1]


def registration(record):
    require(isinstance(record, dict), "missing registration object")
    url, stamp = record.get("html_url"), record.get("created_at")
    number = derive(url, stamp)
    require(type(record.get("id")) is int and str(record["id"]) == number.rsplit("-", 1)[1],
            "GitHub comment ID mismatch")
    return number, url, stamp


def check_code(family, revision):
    match = FAMILY.fullmatch(family)
    require(match and re.fullmatch(family + r"-R" + NN, revision), "invalid family or revision")
    datetime.strptime(match[1], "%Y%m%d")


def verify_registry(text, family, revision, number, url):
    """Verify the canonical table. Never allocate on a missing or empty lookup."""
    check_code(family, revision)
    lines, fence, comment = [], None, False
    for line in text.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        if marker and not comment:
            fence = marker[1]
            continue
        visible = not comment and "<!--" not in line
        for token in re.findall(r"<!--|-->", line):
            comment = token == "<!--"
        if visible:
            lines.append(line)
    require(lines.count(HEADER) == 1, "missing or ambiguous START.md package registry")
    pos = lines.index(HEADER)
    require(pos + 1 < len(lines) and lines[pos+1] == "|---|---|---|---|", "bad registry header")
    seen, comments, artifacts = set(), set(), set()
    matched = False
    for row in lines[pos+2:]:
        if not row.strip():
            break
        cells = [v.strip() for v in row.split("|")]
        require(len(cells) == 6 and not cells[0] and not cells[-1], "bad registry row")
        code = cells[1].strip(chr(96))
        current = cells[3].split()[0].strip(chr(96)) if cells[3] else ""
        check_code(code, current)
        require(code not in seen, "duplicate registry family")
        seen.add(code)
        anchors = re.findall(r"#issuecomment-([0-9]+)\b", cells[2])
        require(len(set(anchors)) == len(anchors) and not comments.intersection(anchors),
                "duplicate registered comment")
        comments.update(anchors)
        links = set(re.findall(r"\((https://github[.]com/[^)]+)\)", cells[2]))
        require(not artifacts.intersection(links), "duplicate registered URL")
        artifacts.update(links)
        if code == family:
            require(current == revision and "(" + url + ")" in cells[2]
                    and number.rsplit("-", 1)[1] in anchors
                    and chr(96) + number + chr(96) in cells[2],
                    "wrong registry revision, comment or number")
            matched = True
        elif number in cells[2].split(chr(96)) or url in cells[2]:
            raise ValueError("package already registered under another family")
    require(matched, "unregistered package family")


def block(record, aliases, family, revision):
    check_code(family, revision)
    values = registration(record) + (family, revision)
    require(aliases and len(set(aliases)) == len(aliases)
            and all(re.fullmatch(ALIAS, a) for a in aliases), "invalid or duplicate task alias")
    rows = [f"- {k}: {v}" for k, v in zip(LABELS, values)]
    rows.extend(f"- Шаг {a}: {values[0]}-{i:02d}" for i, a in enumerate(aliases, 1))
    return "\n".join(rows)


def parse(lines, record=None):
    """Only pass visible Markdown lines outside fences, comments and indented code."""
    rows, steps = {}, {}
    for line in lines:
        for name in LABELS:
            if line.startswith("- " + name + ":"):
                require(name not in rows, "duplicate " + name)
                rows[name] = line.split(":", 1)[1].strip()
        if line.startswith("- Шаг "):
            m = re.fullmatch(r"- Шаг (" + ALIAS + r"): (PKG-[0-9]{8}-[1-9][0-9]*-(?:0[1-9]|[1-9][0-9]+))", line)
            require(m and m[1] not in steps and m[2] not in steps.values(),
                    "invalid or duplicate package step")
            steps[m[1]] = m[2]
    require(all(k in rows for k in LABELS), "missing package ID or registration")
    number, url, stamp, family, revision = values = tuple(rows[k] for k in LABELS)
    check_code(family, revision)
    require(derive(url, stamp) == number, "package ID mismatch")
    require(steps and all(s.rsplit("-", 1)[0] == number for s in steps.values()),
            "missing or foreign package steps")
    if record is not None:
        require(registration(record) == values[:3], "different GitHub registration")
    return number, steps, family, revision, url


def unique(items):
    obj = dict(items)
    require(len(obj) == len(items), "duplicate JSON key")
    return obj


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("comment", help="saved GitHub issue comment JSON, including id/html_url/created_at")
    cli.add_argument("family", help="registered PK-Dnn-YYYYMMDD-nn")
    cli.add_argument("revision", help="full family code plus -Rnn")
    cli.add_argument("aliases", nargs="+", help="stable task aliases in the initial registration order")
    args = cli.parse_args()
    try:
        print(block(load(args.comment), args.aliases, args.family, args.revision))
    except (ValueError, OSError, TypeError) as error:
        cli.error(str(error))
