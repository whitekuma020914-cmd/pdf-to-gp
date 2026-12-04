"""符梁朝向与层数探针。

为什么单独一个探针：TAB 上的时值只能从符梁借（README 第 15 条）。这里锁两件事：

1. **梁可能在谱表下方**。符干朝下的谱（Guitar Pro 导出的总谱很常见）梁画在末弦
   下方，只往上看会一条梁都找不到 —— 于是全部退化成四分（实测《帽子戏法》第 1
   页 33 个小节全部溢出）。
2. **梁盖几层就是多短的音**。纯数字 TAB 没有符干，只有"这一列被几条梁盖住"能
   区分八分/十六分；当成布尔量用，十六分一律写成八分（第 109 小节 6 个十六分
   变成 6 个八分，一小节 2160 tick 对 1440）。

用法: python tools/probe_beam_side.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from extractor import extract  # noqa: E402

FAILS: list[str] = []


def check(name: str, got, want) -> None:
    ok = got == want
    print(f"  {'OK ' if ok else 'FAIL'} {name:<44} got={got!r} want={want!r}")
    if not ok:
        FAILS.append(name)


def make_pdf(
    path: Path,
    *,
    beams: list[tuple[float, float, float, float]],
    notes: list[float],
) -> Path:
    """画一页 4 线 TAB。

    beams 每项 = (x0, y0, x1, y1) 的实心块；notes 是音符的 x（落在第 3 条弦上）。
    """
    x0, y0, gap, bar_w = 70.0, 100.0, 9.0, 110.0
    ys = [y0 + i * gap for i in range(4)]
    doc = pymupdf.open()
    page = doc.new_page(width=x0 * 2 + bar_w, height=200)
    for y in ys:
        page.draw_line((x0, y), (x0 + bar_w, y), width=0.8)
    page.draw_line((x0, ys[0]), (x0, ys[-1]), width=0.8)
    page.draw_line((x0 + bar_w, ys[0]), (x0 + bar_w, ys[-1]), width=0.8)
    for x in notes:
        page.insert_text((x, ys[2] + 2.5), "5", fontsize=7.5, fontname="helv")
    for bx0, by0, bx1, by1 in beams:
        page.draw_rect(pymupdf.Rect(bx0, by0, bx1, by1), color=None, fill=(0, 0, 0))
    doc.save(str(path))
    doc.close()
    return path


def beat_ticks(path: Path) -> list[int]:
    sc = extract(path)
    if not sc.tracks or not sc.tracks[0].measures:
        return []
    # 只取「音符」beat，跳过 repair_rest_gap 补出来的休止 beat —— 本探针锁的是
    # 「符梁层数 → 音符时值」这条映射，小节末尾的补休止与本判据无关。
    return [b.ticks for b in sc.tracks[0].measures[0].beats if b.rest is None]


def main() -> int:
    tmp = ROOT / "out"
    tmp.mkdir(exist_ok=True)
    nx = [115.0, 145.0, 175.0]  # 三个音，都在小节内（70–180）
    beam_x = (112.0, 178.0)
    y_bot = 127.0

    print("A. 梁在谱表下方（符干朝下）")
    p = make_pdf(tmp / "_beam_down1.pdf", beams=[(*beam_x[:1], y_bot + 8, beam_x[1], y_bot + 10.2)], notes=nx)
    check("1 条梁 -> 八分 240", beat_ticks(p), [240, 240, 240])
    p.unlink()

    p = make_pdf(
        tmp / "_beam_down2.pdf",
        beams=[
            (beam_x[0], y_bot + 8, beam_x[1], y_bot + 10.2),
            (beam_x[0], y_bot + 11.4, beam_x[1], y_bot + 13.6),
        ],
        notes=nx,
    )
    check("2 条梁 -> 十六分 120", beat_ticks(p), [120, 120, 120])
    p.unlink()

    print("\nB. 梁在谱表上方（Lovesong 那种）")
    p = make_pdf(tmp / "_beam_up1.pdf", beams=[(beam_x[0], 84.0, beam_x[1], 86.2)], notes=nx)
    check("上方 1 条梁 -> 八分 240", beat_ticks(p), [240, 240, 240])
    p.unlink()

    print("\nC. 没有梁")
    p = make_pdf(tmp / "_beam_none.pdf", beams=[], notes=nx)
    check("无梁 -> 四分 480", beat_ticks(p), [480, 480, 480])
    p.unlink()

    print("\nD. 斜梁（外接框很高，认不出层数）")
    # 用一条高 bbox 的实心块模拟斜梁：只应算"被梁盖住"，不能算成两层
    p = make_pdf(tmp / "_beam_slant.pdf", beams=[(beam_x[0], y_bot + 8, beam_x[1], y_bot + 16)], notes=nx)
    check("斜梁按一条算 -> 八分 240", beat_ticks(p), [240, 240, 240])
    p.unlink()

    print()
    if FAILS:
        print(f"{len(FAILS)} 项失败：" + "，".join(FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
