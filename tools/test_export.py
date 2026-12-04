"""导出器异常路径测试 —— 用故意构造的坏 IR 去撞每一条兜底分支。

真实 PDF 抽出来的 IR 一定是脏的：缺音符、时值算不出来、技巧认不出、小节是空的。
如果这些分支只在测试谱上跑过 0 次，就等于没写。这个脚本把它们全部强制触发一遍，
并断言"兜底之后文件仍然是完整小节"，而不是断言"没有告警"。

    python tools/test_export.py
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PPQ = 480


def track(measures, name="Guitar"):
    return {"name": name, "tuning": [64, 59, 55, 50, 45, 40], "capo": 0, "measures": measures}


def measure(idx, beats, ts=(4, 4)):
    return {"index": idx, "startTick": 0, "timeSignature": list(ts), "beats": beats}


def beat(start, ticks, notes, tuplet=None):
    d = {
        "startTick": start,
        "ticks": ticks,
        "notes": [{"string": s, "fret": f, "ticks": ticks, "tech": t} for s, f, t in notes],
    }
    if tuplet is not None:
        d["tuplet"] = list(tuplet)
    return d


def ir(measures, tracks=None):
    return {
        "scoreIR": "0.1.0",
        "ppq": PPQ,
        "title": "torture",
        "tracks": tracks or [track(measures)],
    }


CASES = [
    {
        "name": "gap_fill",
        "why": "第 2 拍凭空消失（上游漏识别），必须补休止而不是把后面提前",
        "ir": ir([measure(1, [beat(0, 480, [(1, 5, None)]), beat(960, 480, [(2, 7, None)])])]),
        "expect": lambda r: (
            sum(x["ticks"] for x in r["synthesizedRests"]) == 960
            and any(x["reason"] == "gap_fill" for x in r["synthesizedRests"])
            and any(x["reason"] == "tail_fill" for x in r["synthesizedRests"])
        ),
        "desc": "补休止总额 960（中段 480 + 收尾 480）",
    },
    {
        "name": "unrepresentable_duration",
        "why": "200 tick 既不是 16 分也不是三连音，GP 表达不出来 —— 必须降级并留痕",
        "ir": ir([measure(1, [beat(0, 200, [(3, 9, None)])])]),
        # 200 往下最近的可记谱值是附点 16 分 = 180，余下 20 tick 连 32 分都不够
        "expect": lambda r: len(r["durationAdjustments"]) == 1
        and r["durationAdjustments"][0]["emittedTicks"] == 180
        and len(r["warnings"]) >= 1,
        "desc": "降级为 180 tick（附点 16 分）并报 20 tick 无法记谱",
        "allow_note_diff": True,
    },
    {
        "name": "unknown_tech",
        "why": "认不出的技巧（推弦）不能让整个音丢掉",
        "ir": ir([measure(1, [beat(0, 1920, [(1, 7, ["bend"])])])]),
        "expect": lambda r: len(r["unsupported"]) == 1 and r["notes"] == 1,
        "desc": "记 1 条 unsupported，音本身保留",
    },
    {
        "name": "orphan_slide",
        "why": "首个音就带滑音标记 —— 没有源音可挂，必须报错而不是崩",
        "ir": ir([measure(1, [beat(0, 1920, [(4, 12, ["slide_up"])])])]),
        "expect": lambda r: any(u["code"] == "orphan_slide_up" for u in r["unsupported"]),
        "desc": "报 orphan_slide_up 并正常导出",
    },
    {
        "name": "empty_measure",
        "why": "整小节一个音都没抽到（识别失败），不能让 GP 文件坏掉",
        "ir": ir([measure(1, []), measure(2, [beat(0, 1920, [(1, 0, None)])])]),
        # GPIF 对"没有音的小节"不写声部，所以只能断言"补了休止并且明确报出空小节"
        "expect": lambda r: sum(x["ticks"] for x in r["synthesizedRests"]) == 1920
        and [b["measure"] for b in r["restOnlyBars"]] == [1],
        "desc": "空小节补 1920 tick 并登记为 restOnlyBar",
    },
    {
        "name": "odd_meter",
        "why": "3/4 拍号下时值必须按 1440 而不是 1920 算",
        "ir": ir([measure(1, [beat(0, 480, [(1, 3, None)])], ts=(3, 4))]),
        "expect": lambda r: sum(x["ticks"] for x in r["synthesizedRests"]) == 960,
        "desc": "3/4 小节补 960 tick",
    },
    {
        "name": "multi_track",
        "why": "双吉他谱（节奏 + 主音）要能各走各的拍",
        "ir": ir(
            None,
            tracks=[
                track([measure(1, [beat(0, 1920, [(6, 0, None)])])], "Rhythm"),
                track([measure(1, [beat(0, 960, [(1, 12, None)]), beat(960, 960, [(2, 12, None)])])], "Lead"),
            ],
        ),
        "expect": lambda r: r["tracks"] == 2 and r["notes"] == 3,
        "desc": "2 轨 3 音，各自小节独立",
    },
    {
        "name": "triplet",
        "why": "八分三连音（3×160=480）带 tuplet [3,2]，GP 应写 3 个八分 + 3:2 连音，不再降级",
        "ir": ir(
            [
                measure(
                    1,
                    [
                        beat(0, 160, [(5, 3, None)], tuplet=(3, 2)),
                        beat(160, 160, [(5, 4, None)], tuplet=(3, 2)),
                        beat(320, 160, [(5, 5, None)], tuplet=(3, 2)),
                    ],
                )
            ]
        ),
        # 关键断言：不产生 not_representable 降级（这是三连音支持的核心目标）
        "expect": lambda r: not any(
            a["reason"] == "not_representable" for a in r["durationAdjustments"]
        )
        and r["notes"] == 3
        and sum(x["ticks"] for x in r["synthesizedRests"]) == 1440,
        "desc": "三连音写成 3:2 tuplet，不降级，尾补 3 拍休止",
    },
]


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")


def main() -> int:
    node = shutil.which("node")
    if node is None:
        print("找不到 node")
        return 2

    tmp = Path(tempfile.mkdtemp(prefix="irtest_"))
    passed, failed = 0, 0

    for case in CASES:
        ir_path = tmp / f"{case['name']}.ir.json"
        gp_path = tmp / f"{case['name']}.gp"
        rep_path = tmp / f"{case['name']}.export.json"
        ir_path.write_text(json.dumps(case["ir"], ensure_ascii=False), encoding="utf-8")

        r = run(
            [
                node,
                "src/exporter/ir2gp.mjs",
                str(ir_path),
                "-o",
                str(gp_path),
                "--report",
                str(rep_path),
            ]
        )
        if r.returncode != 0:
            print(f"FAIL {case['name']:<26} 导出崩溃: {(r.stderr or r.stdout).strip()[:160]}")
            failed += 1
            continue

        rep = json.loads(rep_path.read_text(encoding="utf-8"))

        # 每个用例都必须产出一个能被重新读回来的 ZIP 容器
        v = run([node, "src/exporter/gpverify.mjs", str(ir_path), str(gp_path)])
        if not rep.get("isZipContainer"):
            print(f"FAIL {case['name']:<26} 产物不是 ZIP")
            failed += 1
            continue

        ok = False
        try:
            ok = bool(case["expect"](rep))
        except Exception as e:  # noqa: BLE001
            print(f"FAIL {case['name']:<26} 断言异常 {e}")
            failed += 1
            continue

        # 额外硬约束：除了明确允许偏差的用例，gp 里的音符必须能对上 IR
        note_ok = v.returncode == 0 or case.get("allow_note_diff")
        if ok and note_ok:
            print(f"PASS {case['name']:<26} {case['desc']}")
            passed += 1
        else:
            why = "断言不成立" if not ok else "回读音符对不上"
            print(f"FAIL {case['name']:<26} {why}")
            for line in (v.stdout or "").strip().splitlines()[:4]:
                print(f"       {line}")
            failed += 1

    print(f"\n通过 {passed} / 失败 {failed}   工作目录 {tmp}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
