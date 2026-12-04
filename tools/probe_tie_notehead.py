#!/usr/bin/env python
"""延续音（tie）与空心符头的判据试验。

来历：真实的四弦贝斯谱（118 小节）暴露两个"TAB 行信息不全"的问题 ——
TAB 上只有数字，时值全靠上方五线谱行借：

  1. 二分音符和四分音符在 TAB 上长得一模一样（都是一个数字、都没有符干）。
     原来默认给四分，于是每处二分都短一拍，最后靠补休止兜住。
     真相写在五线谱的符头码位上：U+E0A3（空心二分）vs U+E0A4（黑符头）。

  2. 一个音的时值跨两个八分位置时，后半不重复写品位（只画连音弧，甚至
     什么都不画）。这些位置被当成缺口补休止，听感上每处多一个停顿。
     判据是「符梁端点在这里、TAB 上却没有数字」—— 梁在、数字不在，是确定
     的事实，比认连音弧可靠（弧和符梁的外接框都是 15.8×2.1，分不开）。

用法：
    python tools/probe_tie_notehead.py             # 只跑判据单测
    python tools/probe_tie_notehead.py 谱.pdf      # 加跑一份真稿的时值审计
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from extractor.symbols import NOTEHEAD_TICKS, Char, detect_noteheads  # noqa: E402


def char(cp: int, font: str = "GPBravuraRegular", size: float = 17.0) -> Char:
    """造一个符头字符。横向尺寸取 Bravura 实测墨迹（upem=1000，1 弦距=250 单位，
    字号 17pt 时符头约 5pt 宽、17pt 高）。"""
    return Char(c=chr(cp), x0=100.0, y0=100.0, x1=105.0, y1=117.0, size=size, font=font)


CASES = [
    # ---- 三个符头码位 ----
    ("全音符 U+E0A2", [char(0xE0A2)], [("whole", 4)]),
    ("二分符头 U+E0A3", [char(0xE0A3)], [("half", 2)]),
    ("黑符头 U+E0A4", [char(0xE0A4)], [("black", 1)]),
    # ---- 字体判据：码位对、字体不对也不行 ----
    ("Arial 里的同一码位不算符头", [char(0xE0A3, "ArialRegular")], []),
    ("Times 里的同一码位不算符头", [char(0xE0A3, "TimesNewRoman")], []),
    # ---- 字体名各种写法都要认 ----
    ("GPBravuraRegular", [char(0xE0A3, "GPBravuraRegular")], [("half", 2)]),
    ("ABCDEF+GPBravura", [char(0xE0A3, "ABCDEF+GPBravura")], [("half", 2)]),
    ("Bravura", [char(0xE0A3, "Bravura")], [("half", 2)]),
    ("Leland", [char(0xE0A3, "Leland")], [("half", 2)]),
    # ---- 反例：休止符码位不是符头 ----
    ("休止符 U+E4E3 不是符头", [char(0xE4E3)], []),
    ("四分休止符 U+E4E5 不是符头", [char(0xE4E5)], []),
    ("GP5 的 'P'（四分休止）不是符头", [char(0x50, "GuitarPro5")], []),
    ("普通字母不是符头", [char(ord("A"))], []),
    # ---- 多个符头 ----
    ("二分 + 三个黑符头", [char(0xE0A3), char(0xE0A4), char(0xE0A4), char(0xE0A4)],
     [("half", 2), ("black", 1), ("black", 1), ("black", 1)]),
]


def run_cases() -> int:
    print("== 符头码位 -> 时值 ==")
    bad = 0
    for desc, chars, want in CASES:
        got = [(h.kind, h.quarters) for h in detect_noteheads(chars)]
        ok = got == want
        bad += 0 if ok else 1
        print(f"  {'PASS' if ok else 'FAIL'}  {desc:<32} 期望 {want} 实得 {got}")
    # 映射表本身：全音符必须是 4 个四分，不能写成别的
    print("\n== 映射表 ==")
    want_map = {0xE0A2: ("whole", 4), 0xE0A3: ("half", 2), 0xE0A4: ("black", 1)}
    ok = NOTEHEAD_TICKS == want_map
    bad += 0 if ok else 1
    print(f"  {'PASS' if ok else 'FAIL'}  NOTEHEAD_TICKS 只有这三个码位")
    print()
    return bad


def audit(pdf: str) -> int:
    """真稿审计：所有小节时值必须恰好填满，且不允许补休止。"""
    from extractor import extract

    print(f"== 真稿时值审计：{Path(pdf).name} ==")
    score = extract(pdf)
    bad = 0
    total = 0
    for tr in score.tracks:
        for m in tr.measures:
            total += 1
            if m.filled_ticks != m.expected_ticks:
                bad += 1
                print(
                    f"  FAIL  m{m.index} {m.filled_ticks}/{m.expected_ticks}"
                    f"（差 {m.expected_ticks - m.filled_ticks}）"
                )
    tied = sum(
        1 for i in score.issues if i.code == "tied_notes_merged"
    )
    merged = sum(
        int(i.message.split("有 ")[1].split(" 处")[0])
        for i in score.issues
        if i.code == "tied_notes_merged"
    )
    notes = sum(len(b.notes) for tr in score.tracks for m in tr.measures for b in m.beats)
    beats = sum(len(m.beats) for tr in score.tracks for m in tr.measures)
    print(f"  小节 {total}  拍 {beats}  音 {notes}")
    print(f"  延续音合并 {merged} 处（{tied} 页）")
    print(f"  时值不匹配 {bad} 小节")
    if bad:
        return 1
    print("  全部小节时值精确填满 —— 没有补休止")
    return 0


def main() -> int:
    bad = run_cases()
    if bad:
        print(f"{bad} 项失败")
        return 1
    if len(sys.argv) > 1:
        return audit(sys.argv[1])
    print(f"全部通过（{len(CASES)} 用例 + 映射表）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
