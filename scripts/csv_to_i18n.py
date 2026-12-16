from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def escape(value: str) -> str:
    return (value.replace("\\", "\\\\")
                 .replace("\r", "\\r")
                 .replace("\n", "\\n"))


def main(src: str, dst: str):
    source = Path(src)
    target = Path(dst)
    rows = list(csv.DictReader(source.open(encoding="utf-8-sig", newline="")))
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write("; SHP Factory UI translations. Generated from the bilingual CSV.\n")
        fh.write("; Keys are stable IDs; keep the same IDs in both language sections.\n\n")
        fh.write("[zh-CN]\n")
        for row in rows:
            fh.write("%s = %s\n" % (row["id"], escape(row["source_zh"])))
        fh.write("\n[en-US]\n")
        for row in rows:
            fh.write("%s = %s\n" % (row["id"], escape(row["english"])))
    print("wrote %d rows to %s" % (len(rows), target))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
