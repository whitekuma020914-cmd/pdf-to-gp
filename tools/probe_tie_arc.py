#!/usr/bin/env python
"""tie 连音弧（延音线）识别判据。

单音 tie 长音（真值「四分连全音符」）：谱面 TAB 只写一个品位数字 + 一条 tie
弧，表示这个音一直延续到小节末。这条判据把 curved blob 里的**短弧（tie）**和
**长弧（slur 圆滑线）**分开，再用弧标记左侧最近的音为 tie 长音。

判据（都来自《帽子戏法》实测）：
  1. tie 弧是 curved blob（两条贝塞尔曲线围出的细长闭环），落在谱表内；
  2. 短弧 = tie（宽 6~20pt），长弧 = slur（宽 64~89pt），双峰分布取 20pt 分界；
  3. tie 弧稳定落在音符右侧 8.7~13.9pt 处，标记左侧最近的那个音。

用法：
    python tools/probe_tie_arc.py              # 只跑判据单测
    python tools/probe_tie_arc.py 谱.pdf       # 加跑真稿审计：tie 长音是否全填满
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from extractor.layout import Blob, TabStaff, tie_arcs  # noqa: E402


def staff(spacing: float = 6.76) -> TabStaff:
    """造一个 6 弦 TAB 谱表，y 取《帽子戏法》第 1 页谱表 3 的实测值（372.4~406.2）。"""
    ys = [372.4 + i * spacing for i in range(6)]
    return TabStaff(page=1, x0=28.3, x1=566.9, ys=ys)


def tie(w: float, cy: float) -> Blob:
    """造一个 curved 短弧（tie）。"""
    return Blob(x0=100.0, y0=cy - 2.35, x1=100.0 + w, y1=cy + 2.35, curved=True)


def slur(w: float, cy: float) -> Blob:
    """造一个 curved 长弧（slur 圆滑线）。"""
    return Blob(x0=100.0, y0=cy - 3.0, x1=100.0 + w, y1=cy + 3.0, curved=True)


CASES = [
    # ---- 短弧 = tie ----
    ("11pt 短弧是 tie", [tie(11.4, 383.6)], 1),
    ("16pt 短弧是 tie", [tie(16.3, 383.6)], 1),
    ("8pt 短弧是 tie（跨小节贴线）", [tie(8.4, 383.6)], 1),
    # ---- 长弧 = slur，不算 tie ----
    ("64pt 长弧是 slur", [slur(64.1, 383.6)], 0),
    ("81pt 长弧是 slur", [slur(81.4, 383.6)], 0),
    ("85pt 长弧是 slur", [slur(84.6, 383.6)], 0),
    # ---- 边界：20pt 分界 ----
    ("恰好 20pt 仍算 tie", [tie(20.0, 383.6)], 1),
    ("21pt 算 slur", [slur(21.0, 383.6)], 0),
    # ---- 非 curved 不算 ----
    ("实心梁块不算 tie", [Blob(100.0, 381.2, 111.4, 385.9)], 0),
    # ---- 落出谱表不算 ----
    ("谱表外的高弧不算", [tie(11.4, 383.6 + 100)], 0),
    # ---- 太高/太矮不算 ----
    ("高 10pt 的弧不算（不是 tie 的扁平弧）",
     [Blob(100.0, 378.6, 111.4, 388.6, curved=True)], 0),
]


def run_cases() -> int:
    print("== tie 弧判据 ==")
    bad = 0
    st = staff()
    for desc, blobs, want in CASES:
        got = len(tie_arcs(st, blobs))
        ok = got == want
        bad += 0 if ok else 1
        print(f"  {'PASS' if ok else 'FAIL'}  {desc:<32} 期望 {want} 实得 {got}")
    print()
    return bad


def audit(pdf: str) -> int:
    """真稿审计：所有被 tie 弧标记的小节必须填满，且不能误伤 slur 小节。

    另外核对跨小节 tie：每个 `tie_across` 的末尾音，下一小节开头必须有同音的
    `tie_destination` 音（否则接续标记丢失）。
    """
    from extractor import extract

    print(f"== 真稿 tie 审计：{Path(pdf).name} ==")
    score = extract(pdf)
    tied = 0
    bad = 0
    for tr in score.tracks:
        for m in tr.measures:
            for b in m.beats:
                if b.tied:
                    tied += 1
                    if m.filled_ticks != m.expected_ticks:
                        bad += 1
                        print(
                            f"  FAIL  {tr.name} m{m.index} tie 音未填满："
                            f"{m.filled_ticks}/{m.expected_ticks}"
                        )
    print(f"  tie 长音 {tied} 处，未填满 {bad} 处")

    # 跨小节 tie：tie_across 的末尾音，下一小节开头必须有 tie_destination 同音
    cross = 0
    dest = 0
    for tr in score.tracks:
        by_index = {m.index: m for m in tr.measures}
        for m in tr.measures:
            for b in m.beats:
                if not b.tie_across:
                    continue
                cross += 1
                nxt = by_index.get(m.index + 1)
                if nxt is None or not nxt.beats:
                    bad += 1
                    print(f"  FAIL  {tr.name} m{m.index} 跨小节 tie 找不到下一小节")
                    continue
                first = next((bb for bb in nxt.beats if bb.rest is None), None)
                if first is None:
                    bad += 1
                    print(f"  FAIL  {tr.name} m{m.index} 下一小节无音可接")
                    continue
                src = {(n.string, n.fret) for n in b.notes}
                got = [n for n in first.notes if (n.string, n.fret) in src and n.tie_destination]
                if not got:
                    bad += 1
                    print(
                        f"  FAIL  {tr.name} m{m.index}→{nxt.index} 下一小节开头"
                        f"缺少 tie_destination 同音"
                    )
                else:
                    dest += 1
    print(f"  跨小节 tie {cross} 处，tie_destination 正确标记 {dest} 处，缺失 {cross - dest} 处")
    if bad:
        return 1
    print("  所有 tie 长音都精确填满小节")
    return 0


def main() -> int:
    bad = run_cases()
    if bad:
        print(f"{bad} 项失败")
        return 1
    if len(sys.argv) > 1:
        return audit(sys.argv[1])
    print(f"全部通过（{len(CASES)} 用例）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
