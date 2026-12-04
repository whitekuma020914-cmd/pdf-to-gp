#!/usr/bin/env python
"""矩形休止符识别的单元试验：正例、反例、歧义例，一个萝卜一个坑。

为什么要有这个脚本：全休止符和二分休止符是**两个一模一样的实心矩形**，
唯一的区别是"贴在弦线的哪一侧"。这种判据最容易出的错不是漏检，而是
**把别的东西认成休止符**（斜符梁、粗符梁、加粗的横线），而且认错之后
谱面上看起来完全正常 —— 只有拿反例怼它才暴露得出来。

用法： python tools/probe_rect_rest.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from extractor.layout import Blob, Seg, TabStaff  # noqa: E402
from extractor.repair import repair_whole_bar_rests  # noqa: E402
from extractor.symbols import detect_rect_rests  # noqa: E402
from scoreir.model import PPQ, Beat, Measure, Rest, Score, Track  # noqa: E402

SPACING = 11.0
YS = [100.0 + i * SPACING for i in range(6)]  # 六条弦线
STAFF = TabStaff(page=1, ys=YS, x0=55.0, x1=545.0)
# 尺寸照 Bravura 的实测墨迹来：休止符矩形 1.13 弦距宽、0.58 弦距高。
# 之前用的 0.58 x 0.33 是拍脑袋的，比真值小一半，等于在给门限放水。
W, H = 1.13 * SPACING, 0.58 * SPACING


def hang(line_idx: int, x: float = 200.0) -> Blob:
    """顶边贴第 line_idx 条线 -> 应该认成全休止符。"""
    y = YS[line_idx]
    return Blob(x - W / 2, y, x + W / 2, y + H)


def sit(line_idx: int, x: float = 200.0) -> Blob:
    """底边贴第 line_idx 条线 -> 应该认成二分休止符。"""
    y = YS[line_idx]
    return Blob(x - W / 2, y - H, x + W / 2, y)


CASES: list[tuple[str, list[Blob], list[Seg], list[tuple[str, int]]]] = [
    # (说明, 色块, 符干, 期望结果 [(duration, ticks), ...])
    ("全休止符：挂在第 3 弦线下沿", [hang(2)], [], [("whole", 1920)]),
    ("二分休止符：坐在第 4 弦线上沿", [sit(3)], [], [("half", 960)]),
    ("二分休止符：坐在第 1 弦线上沿", [sit(0)], [], [("half", 960)]),
    ("全休止符：挂在第 5 弦线下沿", [hang(4)], [], [("whole", 1920)]),
    # ---- 反例：必须一个都不认 ----
    ("斜的填充四边形（斜符梁）", [Blob(200, 105, 214, 109, axis_aligned=False)], [], []),
    ("有符干穿过的色块（符梁）", [hang(2, 300)], [Seg(300, 101, 300, 130, 2.6)], []),
    ("悬在两条弦线正中间（不贴任何线）", [Blob(200, 103.7, 206.4, 107.3)], [], []),
    ("太宽的色块（加粗横线）", [Blob(200, 100, 260, 102)], [], []),
    ("太高的色块（实心方块）", [Blob(200, 100, 208, 108)], [], []),
    # 实测反例：真实谱面里最像休止符矩形的是符梁/连音线，
    # 量下来宽 2.2~3.0 弦距、高 0.63~0.76 弦距、宽高比 3.5~4.0
    ("贴线的符梁（宽 2.3 弦距、高 0.7 弦距）",
     [Blob(200, 100, 200 + 2.3 * SPACING, 100 + 0.7 * SPACING)], [], []),
    # 薄片正好压在中线上：挂/坐两种解释都成立 -> 宁可不认
    ("薄片正好压在中线（歧义）", [Blob(200, 121.5, 206.4, 122.5)], [], []),
]


def run_geometry() -> int:
    print("== 几何判定 ==")
    bad = 0
    for desc, blobs, stems, want in CASES:
        got = detect_rect_rests(blobs, STAFF, stems)
        actual = [(g.duration, g.ticks) for g in got]
        ok = actual == want
        bad += 0 if ok else 1
        print(f"  {'PASS' if ok else 'FAIL'}  {desc:<26} 期望 {want} 实得 {actual}")
    return bad


def run_whole_bar() -> int:
    """非 4/4 里画一个全休止符 -> 时值应改成整小节（1440），并标记来源。"""
    print("\n== 非 4/4 的整小节休止 ==")
    bad = 0
    for sig, want in [((3, 4), 1440), ((4, 4), 1920), ((2, 4), 960)]:
        m = Measure(index=1, start_tick=0, time_sig=sig)
        m.beats.append(
            Beat(start_tick=0, ticks=PPQ * 4, rest=Rest(ticks=PPQ * 4, source="rect"))
        )
        score = Score(tracks=[Track(measures=[m])])
        repair_whole_bar_rests(score)
        ok = m.filled_ticks == want and m.beats[0].rest.ticks == want
        # 4/4 本来就不用改，来源应保持 rect；其余改成 whole_bar
        src_ok = m.beats[0].rest.source == ("rect" if sig == (4, 4) else "whole_bar")
        bad += 0 if (ok and src_ok) else 1
        print(
            f"  {'PASS' if ok and src_ok else 'FAIL'}  {sig[0]}/{sig[1]} 全休止符 -> "
            f"{m.filled_ticks} tick, source={m.beats[0].rest.source}（期望 {want}）"
        )
    return bad


def main() -> int:
    bad = run_geometry() + run_whole_bar()
    print()
    if bad:
        print(f"{bad} 项失败")
        return 1
    print(f"全部通过（{len(CASES)} 个几何用例 + 3 个拍号用例）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
