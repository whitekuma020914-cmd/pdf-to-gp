"""对照标准答案评测抽取器。

这正是"合成数据工厂"的价值：谱面由 spec 生成，所以标注是免费的、像素级精确的。
换成人工标注的真实谱，这一页的成本是几十块钱和半天时间。

指标：
  note_f1     按 (弦, 品, 起始 tick) 精确匹配 —— 最严格，错一个 tick 就算错
  note_recall 只看 (弦, 品) —— 忽略节奏，衡量"音有没有读错"
  bar_exact   整小节完全正确的比例 —— 用户能直接接受的比例
"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from extractor import extract  # noqa: E402
from make_fixture import ground_truth  # noqa: E402
from scoreir.model import PPQ  # noqa: E402


def _gt_tuples() -> list[Counter]:
    bars = ground_truth()["bars"]
    out = []
    for bar in bars:
        c: Counter = Counter()
        for ev in bar["events"]:
            tick = int(round(ev["pos"] * PPQ))
            for n in ev["notes"]:
                c[(n["string"], n["fret"], tick)] += 1
            if ev.get("rest"):
                # 休止符也进同一张对照表：漏检一个休止符和漏检一个音一样算错
                dur_ticks = {
                    "whole": PPQ * 4,
                    "half": PPQ * 2,
                    "quarter": PPQ,
                    "eighth": PPQ // 2,
                    "16th": PPQ // 4,
                }
                c[("rest", dur_ticks.get(ev["rest"], PPQ), tick)] += 1
        out.append(c)
    return out


def main() -> int:
    pdf = ROOT / "fixtures" / "fixture_tab.pdf"
    score = extract(pdf)
    track = score.tracks[0]

    gt = _gt_tuples()
    ex: list[Counter] = []
    for m in track.measures:
        c: Counter = Counter()
        for b in m.beats:
            for n in b.notes:
                c[(n.string, n.fret, b.start_tick)] += 1
            if b.rest is not None:
                c[("rest", b.rest.ticks, b.start_tick)] += 1
        ex.append(c)

    print(f"{'bar':>4} {'gt':>4} {'got':>4} {'ok':>3}  说明")
    tp = gt_total = ex_total = 0
    bar_exact = 0
    pitch_hits = pitch_total = 0
    rest_hit = rest_gt = rest_ex = 0

    for i, (g, e) in enumerate(zip(gt, ex), start=1):
        hit = sum((g & e).values())
        tp += hit
        gt_total += sum(g.values())
        ex_total += sum(e.values())
        pitch_g = Counter((s, f) for s, f, _ in g if s != "rest")
        pitch_e = Counter((s, f) for s, f, _ in e if s != "rest")
        pitch_hits += sum((pitch_g & pitch_e).values())
        pitch_total += sum(pitch_g.values())
        rest_gt += sum(n for (s, _, _), n in g.items() if s == "rest")
        rest_ex += sum(n for (s, _, _), n in e.items() if s == "rest")
        rest_hit += sum(n for (s, _, _), n in (g & e).items() if s == "rest")

        status = "OK" if g == e else "DIFF"
        if g == e:
            bar_exact += 1
        detail = ""
        if g != e:
            miss = g - e
            extra = e - g
            if miss:
                detail += " 漏 " + str(sorted(((s, f, t) for (s, f, t), n in miss.items() for _ in range(n)), key=str))
            if extra:
                detail += " 多 " + str(sorted(((s, f, t) for (s, f, t), n in extra.items() for _ in range(n)), key=str))
        print(f"{i:>4} {sum(g.values()):>4} {sum(e.values()):>4} {status:>4} {detail}")

    n = len(gt)
    prec = tp / ex_total if ex_total else 0
    rec = tp / gt_total if gt_total else 0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0
    print()
    print(f"note precision  {prec:6.1%}   ({tp}/{ex_total})")
    print(f"note recall     {rec:6.1%}   ({tp}/{gt_total})")
    print(f"note F1         {f1:6.1%}")
    print(f"pitch-only 召回 {pitch_hits / pitch_total:6.1%}   ({pitch_hits}/{pitch_total})")
    if rest_gt:
        print(
            f"rest 检出       {rest_hit / rest_gt:6.1%}   ({rest_hit}/{rest_gt})"
            f"   多检 {rest_ex - rest_hit}"
        )
    print(f"bar exact match {bar_exact / n:6.1%}   ({bar_exact}/{n})")
    print(f"平均信度        {score.summary()['meanConfidence']}")
    return 0 if f1 > 0.999 else 1


if __name__ == "__main__":
    raise SystemExit(main())
