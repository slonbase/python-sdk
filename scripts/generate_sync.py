"""Writes src/slonbase/_sync from src/slonbase/_async.

python scripts/generate_sync.py           writes the files
python scripts/generate_sync.py --check   fails when they aren't up to date
"""

import re
import sys
from pathlib import Path

SOURCE = Path(__file__).parent.parent / "src" / "slonbase" / "_async"
TARGET = SOURCE.parent / "_sync"
HEADER = "# Generated from ../_async by scripts/generate_sync.py: change that file, not this one.\n"

REPLACEMENTS = [
    (r".*# async only\n", ""),
    (r"\bfrom anyio import sleep\b", "from time import sleep"),
    (r"\bStopAsyncIteration\b", "StopIteration"),
    (r"\b__a(iter|next)__\b", r"__\1__"),
    (r"\ba(iter_bytes|read)\b", r"\1"),
    (r"\basync (def|with|for)\b", r"\1"),
    (r"\bawait ", ""),
    (r"\bAsync(?=[A-Z])", ""),
    (r"\baclose\b", "close"),
    (r"\b__a(enter|exit)__\b", r"__\1__"),
]


def convert(text: str) -> str:
    for pattern, replacement in REPLACEMENTS:
        text = re.sub(pattern, replacement, text)
    return HEADER + text


def main() -> None:
    wanted = {path.name: convert(path.read_text()) for path in sorted(SOURCE.glob("*.py"))}
    if "--check" in sys.argv:
        found = {path.name: path.read_text() for path in TARGET.glob("*.py")}
        if found != wanted:
            sys.exit("src/slonbase/_sync isn't up to date: run python scripts/generate_sync.py")
        return
    TARGET.mkdir(exist_ok=True)
    for name, text in wanted.items():
        (TARGET / name).write_text(text)


if __name__ == "__main__":
    main()
