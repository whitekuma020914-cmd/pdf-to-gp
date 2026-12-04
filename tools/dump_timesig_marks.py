"""临时工具：把某页的拍号字形连同坐标/字号/字体都打出来，看清它是怎么画的。

用法: python tools/dump_timesig_marks.py <pdf> [页码, 默认1]
"""
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

NAMES = {0xE080 + i: str(i) for i in range(10)}
NAMES[0xE08A] = "C(common)"
NAMES[0xE08B] = "C/(cut)"


def main(argv: list[str]) -> int:
    path = argv[0]
    page_no = int(argv[1]) if len(argv) > 1 else 1
    doc = pymupdf.open(path)
    page = doc[page_no - 1]
    print(f"{Path(path).name} 第 {page_no}/{doc.page_count} 页  {page.rect}")

    rows = []
    d = page.get_text("rawdict")
    for block in d.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                for ch in span.get("chars", []):
                    cp = ord(ch["c"])
                    if cp not in NAMES:
                        continue
                    x0, y0, x1, y1 = ch["bbox"]
                    rows.append((round(y0, 1), round(x0, 1), NAMES[cp], span["font"],
                                 round(span["size"], 1), round(x1 - x0, 1), round(y1 - y0, 1)))
    rows.sort()
    print(f"共 {len(rows)} 个拍号字形（按 y 排序）")
    print("   y0      x0   字形        字体                      size   w     h")
    for r in rows:
        print(f"  {r[0]:7.1f} {r[1]:6.1f}  {r[2]:<10s} {r[3]:<24s} {r[4]:5.1f} {r[5]:5.1f} {r[6]:5.1f}")
    doc.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
