"""临时工具：扫描一批 PDF，报告拍号线索（字形 U+E080..E08B 与文字层 x/y）。

用法: python tools/scan_timesig_corpus.py <目录或PDF>...

只做粗筛，不做完整抽取：读字符层，找拍号字形与 "n/m" 文本。
"""
from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

import pymupdf

SIG_GLYPH = {0xE080 + i: str(i) for i in range(10)}
SIG_GLYPH[0xE08A] = "C"
SIG_GLYPH[0xE08B] = "C/"  # cut time

TEXT_SIG = re.compile(r"(?<!\d)(\d{1,2})\s*/\s*(\d{1,2})(?!\d)")


def scan_pdf(path: Path) -> dict:
    doc = pymupdf.open(path)
    glyphs: Counter[str] = Counter()
    texts: list[str] = []
    pages_with = 0
    for pno, page in enumerate(doc, 1):
        hit = False
        d = page.get_text("rawdict")
        for block in d.get("blocks", []):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    for ch in span.get("chars", []):
                        cp = ord(ch["c"])
                        if cp in SIG_GLYPH:
                            glyphs[SIG_GLYPH[cp]] += 1
                            hit = True
        for m in TEXT_SIG.finditer(page.get_text()):
            n, den = int(m.group(1)), int(m.group(2))
            if n in (2, 3, 4, 5, 6, 7, 9, 12) and den in (2, 4, 8, 16):
                texts.append(m.group(0))
                hit = True
        pages_with += hit
    doc.close()
    return {
        "pages": doc.page_count if False else None,
        "glyphs": dict(glyphs),
        "texts": Counter(texts),
        "pages_with": pages_with,
    }


def main(argv: list[str]) -> int:
    targets: list[Path] = []
    for a in argv:
        p = Path(a)
        if p.is_dir():
            targets.extend(sorted(p.rglob("*.pdf")))
        elif p.suffix.lower() == ".pdf":
            targets.append(p)
    if not targets:
        print("没有找到 PDF")
        return 1

    for p in targets:
        try:
            r = scan_pdf(p)
        except Exception as e:  # noqa: BLE001
            print(f"{p.name:44s} 读取失败: {e}")
            continue
        g = " ".join(f"{k}×{v}" for k, v in sorted(r["glyphs"].items()))
        t = " ".join(f"{k}×{v}" for k, v in sorted(r["texts"].items()))
        flag = ""
        if r["texts"] and r["glyphs"]:
            flag = "  <== 字形+文字同时出现"
        print(f"{p.name:44s} 字形[{g or '-'}]  文字[{t or '-'}]{flag}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
