"""打印一页的谱表几何：y 顺序、x 范围、弦数、系统间隙、左侧文字标签。"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
import pymupdf
from extractor.layout import inspect
from extractor.text import read_chars

pdf, pages = sys.argv[1], [int(x) for x in sys.argv[2:]] or [1]
doc = pymupdf.open(pdf)
for pno in pages:
    page = doc[pno - 1]
    chars = read_chars(page)
    cands = inspect(page, pno, chars=chars)
    print(f"===== page {pno}  candidates={len(cands)}")
    prev = None
    for i, c in enumerate(cands):
        st = c.staff
        gap = "" if prev is None else f"gap={st.y_top - prev.y_bottom:7.1f}"
        print(f"  {i}: {c.kind:8s} n={len(st.ys)} y={st.y_top:7.1f}..{st.y_bottom:7.1f} "
              f"x={st.x0:6.1f}..{st.x1:6.1f} sp={st.spacing:5.2f} {gap}")
        prev = st
    rows = []
    for b in page.get_text("rawdict")["blocks"]:
        if b.get("type") != 0:
            continue
        for l in b["lines"]:
            for s in l["spans"]:
                t = "".join(c["c"] for c in s["chars"]).strip()
                if t and s["bbox"][0] < 160 and len(t) <= 24:
                    rows.append((round(s["bbox"][1], 1), round(s["bbox"][0], 1), round(s["size"], 1), s["font"], t))
    for r in sorted(rows)[:20]:
        print("   label", r)
