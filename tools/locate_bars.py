"""临时工具：把每页打印的小节号与系统 y 归位，用来定位"谱面第几小节在哪一页"。

用法: python tools/locate_bars.py <pdf>
"""
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf


def main(argv: list[str]) -> int:
    doc = pymupdf.open(argv[0])
    print(f"{Path(argv[0]).name}  {doc.page_count} 页")
    for pno, page in enumerate(doc, 1):
        d = page.get_text("rawdict")
        nums = []
        for b in d["blocks"]:
            if b.get("type") != 0:
                continue
            for line in b["lines"]:
                for span in line["spans"]:
                    s = "".join(c["c"] for c in span["chars"]).strip()
                    if not s.isdigit() or len(s) > 3:
                        continue
                    if not (7.0 <= span["size"] <= 9.0):
                        continue
                    x0, y0, x1, y1 = span["bbox"]
                    nums.append((round(y0, 1), round(x0, 1), s))
        nums.sort()
        # 同一行（y 差 < 3）合并成一条系统
        rows: list[list[tuple]] = []
        for n in nums:
            if rows and abs(n[0] - rows[-1][0][0]) < 3:
                rows[-1].append(n)
            else:
                rows.append([n])
        desc = " | ".join(
            f"y{r[0][0]:.0f}: " + ",".join(x[2] for x in sorted(r, key=lambda t: t[1]))
            for r in rows
        )
        print(f"  p{pno:2d}  {desc}")
    doc.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
