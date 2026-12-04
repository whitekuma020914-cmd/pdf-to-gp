#!/usr/bin/env python
"""单小节补休止试验：验证「补出来的休止」在 .gp 里是否还能占满整小节。

背景：IR 没有 Rest 模型，缺口由导出层用「空拍」补齐。但 alphaTab 的 GPIF
写出器在**整小节一个音都没有**时根本不写声部（`<Voices>-1 -1 -1 -1</Voices>`），
于是回读只能补一个四分休止 —— 这个小节就"塌"成 480 tick。

这个脚本把缺口类型拆开，逐个小节跑，回答一个问题：
**到底是「补的休止塌了」，还是只有「整小节无音」这一种才塌。**

用法： python tools/probe_single_bar_rest.py
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PPQ = 480
BAR = 4 * PPQ  # 1920


TUNING = [64, 59, 55, 50, 45, 40]  # string 1..6，与 IR 约定一致（1 = 最高音弦）


def note(string: int, fret: int) -> dict:
    return {
        "string": string,
        "fret": fret,
        "duration": "quarter",
        "ticks": 480,
        # 必须按调弦算真实音高：写死 40+fret 会让音高校验失去意义
        "midi": TUNING[string - 1] + fret,
        "confidence": 0.9,
        "page": 1,
        "bbox": [0, 0, 0, 0],
    }


def beat(start: int, ticks: int, notes: list[dict]) -> dict:
    return {
        "startTick": start,
        "ticks": ticks,
        "duration": "quarter",
        "confidence": 0.9,
        "notes": notes,
    }


def measure(index: int, beats: list[dict]) -> dict:
    filled = sum(b["ticks"] for b in beats)
    return {
        "index": index,
        "startTick": (index - 1) * BAR,
        "timeSignature": [4, 4],
        "expectedTicks": BAR,
        "filledTicks": filled,
        "bbox": [0, 0, 0, 0],
        "beats": beats,
    }


def ir(measures: list[dict]) -> dict:
    return {
        "scoreIR": "1.0",
        "ppq": PPQ,
        "title": "single bar probe",
        "source": "synthetic",
        "route": "vector",
        "pageCount": 1,
        "tracks": [
            {
                "name": "Guitar",
                "tuning": [64, 59, 55, 50, 45, 40],
                "capo": 0,
                "measures": measures,
            }
        ],
        "issues": [],
        "summary": {},
    }


# --------------------------------------------------------------------------- #
# 用例：每一条都只差「缺口在哪儿」
# --------------------------------------------------------------------------- #
CASES = [
    {
        "name": "01_note_whole",
        "reason": "整小节一个全音符，无缺口（对照组）",
        "ir": ir([measure(1, [beat(0, 1920, [note(1, 0)])])]),
        "expect": 1920,
    },
    {
        "name": "02_tail_fill_1440",
        "reason": "四分音符 + 尾部补 1440（3 拍）",
        "ir": ir([measure(1, [beat(0, 480, [note(1, 5)])])]),
        "expect": 1920,
    },
    {
        "name": "03_lead_fill_960",
        "reason": "前半空 960，二分音符在第 3 拍",
        "ir": ir([measure(1, [beat(960, 960, [note(1, 5)])])]),
        "expect": 1920,
    },
    {
        "name": "04_lead_fill_1440",
        "reason": "音在最后一拍，头部补 1440",
        "ir": ir([measure(1, [beat(1440, 480, [note(1, 5)])])]),
        "expect": 1920,
    },
    {
        "name": "05_gap_and_tail",
        "reason": "头有声、中间空一拍、尾部空两拍（缺口最多）",
        "ir": ir(
            [
                measure(
                    1,
                    [beat(0, 480, [note(1, 5)]), beat(960, 480, [note(2, 7)])],
                )
            ]
        ),
        "expect": 1920,
    },
    {
        "name": "06_eighth_tail",
        "reason": "八分音符 + 补 1680（含附点与多级拆分）",
        "ir": ir([measure(1, [beat(0, 240, [note(1, 5)])])]),
        "expect": 1920,
    },
    {
        "name": "07_seventeenth_tail",
        "reason": "32 分音符 + 补 1860（多级拆分的最坏情况）",
        "ir": ir([measure(1, [beat(0, 60, [note(1, 5)])])]),
        "expect": 1920,
    },
    {
        "name": "08_no_beats",
        "reason": "整小节抽到 0 个音（识别失败/全休止）",
        "ir": ir([measure(1, [])]),
        "expect": 1920,
    },
    {
        "name": "09_beats_without_notes",
        "reason": "4 个拍都在，但每个拍都没挂音",
        "ir": ir(
            [
                measure(
                    1,
                    [
                        beat(0, 480, []),
                        beat(480, 480, []),
                        beat(960, 480, []),
                        beat(1440, 480, []),
                    ],
                )
            ]
        ),
        "expect": 1920,
    },
    {
        "name": "10_two_bars_second_only",
        "reason": "m1 全空、m2 正常，看空小节会不会污染后面的小节",
        "ir": ir([measure(1, []), measure(2, [beat(0, 1920, [note(1, 3)])])]),
        "expect": 1920,
    },
]


def run_node(script: Path, *args: str) -> subprocess.CompletedProcess:
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("找不到 node")
    return subprocess.run(
        [node, str(script), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def gpif_stats(gp_path: Path) -> dict:
    """直接从 GPIF 看写进去的东西，不经过 alphaTab 的读入逻辑。"""
    with zipfile.ZipFile(gp_path) as z:
        raw = z.read("Content/score.gpif").decode("utf-8", "replace")
    voices_ref = re.search(r"<Voices>([-\d\s]+)</Voices>", raw)
    return {
        "beats": len(re.findall(r"<Beat id=", raw)),
        "notes": len(re.findall(r"<Note id=", raw)),
        "durations": re.findall(r"<Duration>(-?\d+)</Duration>", raw),
        "voiceRef": voices_ref.group(1).strip() if voices_ref else "(none)",
    }


def fmt_beats(bars: list[dict]) -> str:
    parts = []
    for b in bars:
        tag = "r" if b["isRest"] else ("+".join(b["notes"]) or "?")
        dot = "." * b["dots"]
        parts.append(f"{b['dur']}{dot}({tag})")
    return " + ".join(parts) if parts else "(无拍)"


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="singlebar_"))
    exporter = ROOT / "src" / "exporter" / "ir2gp.mjs"
    dumper = ROOT / "tools" / "dump_gp.mjs"

    print(f"临时目录: {tmp}\n")

    rows = []
    for case in CASES:
        stem = case["name"]
        ir_path = tmp / f"{stem}.ir.json"
        gp_path = tmp / f"{stem}.gp"
        ir_path.write_text(json.dumps(case["ir"], ensure_ascii=False), encoding="utf-8")

        exp = run_node(exporter, str(ir_path), "-o", str(gp_path))
        if exp.returncode != 0:
            rows.append({"case": stem, "verdict": "EXPORT_FAIL", "detail": exp.stderr[-300:]})
            continue

        report = json.loads((tmp / f"{stem}.export.json").read_text(encoding="utf-8"))
        dump = json.loads(run_node(dumper, str(gp_path)).stdout)

        bars = dump["tracks"][0]["bars"]
        stats = gpif_stats(gp_path)
        rest_ticks = sum(x["ticks"] for x in report["synthesizedRests"])

        # 逐小节比对：用小节数 ≠ 1 的用例（10）时，拿总和比单小节期望会假报错
        expect_bars = [m["expectedTicks"] for m in case["ir"]["tracks"][0]["measures"]]
        actual_bars = [b["ticks"] for b in bars]
        bad_bars = [
            i + 1
            for i, exp in enumerate(expect_bars)
            if i >= len(actual_bars) or abs(actual_bars[i] - exp) > 0.5
        ]
        collapsed_bars = [
            i for i in bad_bars if i - 1 < len(bars) and not bars[i - 1]["beats"]
        ]

        if not bad_bars:
            verdict = "OK"
        elif collapsed_bars:
            verdict = "COLLAPSED"
        else:
            verdict = "BAD"

        rows.append(
            {
                "case": stem,
                "verdict": verdict,
                "reason": case["reason"],
                "rest": rest_ticks,
                "gpifBeats": stats["beats"],
                "voiceRef": stats["voiceRef"],
                "barTicks": ",".join(str(t) for t in actual_bars),
                "total": sum(actual_bars),
                "expect": ",".join(str(t) for t in expect_bars),
                "layout": fmt_beats(bars[0]["beats"]) if bars else "(无小节)",
                "badBars": bad_bars,
                "restOnlyBars": [b["measure"] for b in report["restOnlyBars"]],
                "warnings": report["warnings"],
            }
        )

    # ---------------- 输出 ----------------
    head = f"{'用例':<26}{'判定':<11}{'补休止':>7}{'GPIF拍':>7}{'回读tick':>11}{'期望':>9}  说明"
    print(head)
    print("-" * len(head))
    for r in rows:
        if r["verdict"] == "EXPORT_FAIL":
            print(f"{r['case']:<26}导出失败  {r['detail']}")
            continue
        print(
            f"{r['case']:<26}{r['verdict']:<11}{r['rest']:>7}{r['gpifBeats']:>7}"
            f"{r['barTicks']:>11}{r['expect']:>9}  {r['reason']}"
        )

    print("\n--- 每小节的拍结构（回读结果）---")
    for r in rows:
        if r["verdict"] == "EXPORT_FAIL":
            continue
        print(f"{r['case']:<26} voiceRef={r['voiceRef']:<14} {r['layout']}")

    print("\n--- 结论 ---")
    ok = [r for r in rows if r.get("verdict") == "OK"]
    collapsed = [r for r in rows if r.get("verdict") == "COLLAPSED"]
    bad = [r for r in rows if r.get("verdict") == "BAD"]
    print(f"整小节时值精确: {len(ok)}    塌陷: {len(collapsed)}    其他异常: {len(bad)}")
    if collapsed:
        print("\n塌陷用例（回读时值不足，且该小节在文件里确实没有拍）：")
        for r in collapsed:
            print(
                f"  {r['case']:<26} 坏小节 {r['badBars']} "
                f"回读 {r['barTicks']} / 期望 {r['expect']}  —  {r['reason']}"
            )
    if bad:
        print("\n真异常（文件里写了拍，但时值对不上）：")
        for r in bad:
            print(f"  {r['case']:<26} 坏小节 {r['badBars']} 回读 {r['barTicks']} / 期望 {r['expect']}")
    print(f"\n产物: {tmp}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
