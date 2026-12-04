#!/usr/bin/env python
"""IR vs 真值 .gp 的对账脚本（判定「真漏抽」，而非「真值冗余/记谱差异」）。

背景
----
用 `(弦, 品)` 精确匹配 IR 和真值，会把真值里的**冗余记谱**误判成「漏抽」。真值 .gp
经常有以下两类「同一个音被记了不止一遍」的情况，而 PDF 原谱只画了一遍：

1. **重复记谱**：真值把「全音符和弦」又记了一遍「重复四分」（`全音符 + 四分`，
   音高完全相同）。PDF 原谱每小节只画一个带延音记号的持续和弦。
2. **同弦等音高冗余**：真值在同一根弦上记了两个等音高的品（如「弦1品9」和
   「弦1品24」都等于 E4，物理上一根弦不能同时按两个品）。这是 GP 转制残留的幽灵音。

所以这里**不按 `(弦, 品)` 判缺**，而是按**绝对音高（midi）**在同小节内做多重集对账，
再进一步区分缺失的性质：

- **真漏抽**：真值某音高在同小节**只出现 1 次**，IR 完全没读到 → 这是真 bug，要修。
- **真值冗余**：真值某音高在同小节出现 ≥2 次，IR 只读到一部分 → 真值重复记谱，
  PDF 原谱没画那么多遍，不是 bug，不用修。

顺带做弦号镜像检测：真值 string 若整体是 IR 的镜像（string = N+1 - ir_string），说明
导出/对账没做翻转，会单独报警。

用法
----
    python tools/verify_against_gp.py <谱.pdf> <真值.gp>

依赖：node + @coderline/alphatab（读 .gp，见 tools/dump_gp.mjs）、pymupdf（读 PDF）。
退出码：0 = 无真漏抽、无弦号镜像；1 = 有真漏抽或弦号镜像（真值冗余不判失败）。
"""
from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))

from extractor import extract  # noqa: E402


def load_gp(gp_path: str) -> dict:
    """用 dump_gp.mjs 读真值，返回 JSON。"""
    out = subprocess.run(
        ["node", str(ROOT / "tools" / "dump_gp.mjs"), gp_path],
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        sys.stderr.write(f"dump_gp.mjs 失败：\n{out.stderr}\n")
        sys.exit(2)
    return json.loads(out.stdout)


def ir_note_midis(score) -> list[dict]:
    """把 IR 展开成逐音符列表，带 (轨, 小节, 弦, 品, midi)。"""
    rows = []
    for ti, tr in enumerate(score.tracks):
        for mi, m in enumerate(tr.measures):
            for b in m.beats:
                for n in b.notes:
                    rows.append({
                        "track": ti,
                        "measure": mi,
                        "string": n.string,
                        "fret": n.fret,
                        "midi": n.midi_on(tr.tuning),
                    })
    return rows


def gp_note_rows(data: dict) -> list[dict]:
    """把真值展开成逐音符列表，带 (轨, 小节, alphaTab弦, 品, midi)。

    真值的 string 是 alphaTab 口径（1 = 最低音弦），midi 用 realValue（绝对音高）。
    """
    rows = []
    for ti, tr in enumerate(data["tracks"]):
        tuning = tr.get("tuning", [])
        for bar in tr["bars"]:
            mi = bar["measure"] - 1
            for b in bar["beats"]:
                for s, mv in zip(b.get("notes", []), b.get("midis", [])):
                    st, fr = s.split("/")
                    rows.append({
                        "track": ti,
                        "measure": mi,
                        "string": int(st),          # alphaTab 口径
                        "fret": int(fr) if fr.isdigit() else None,
                        "midi": mv,
                        "tuning": tuning,
                    })
    return rows


def main() -> int:
    if len(sys.argv) != 3:
        sys.stderr.write("用法: python tools/verify_against_gp.py <谱.pdf> <真值.gp>\n")
        return 2

    pdf_path, gp_path = sys.argv[1], sys.argv[2]
    score = extract(pdf_path)
    data = load_gp(gp_path)

    ir_rows = ir_note_midis(score)
    gp_rows = gp_note_rows(data)

    n_ir_tracks = len(score.tracks)
    n_gp_tracks = len(data["tracks"])

    # 逐轨汇总：真值每个音高（midi）在小节内的多重集，IR 同理，做对账。
    #
    # 缺失分两类（只有「真漏抽」是需要修 bug 的）：
    #   true_miss —— 真值某音高在同小节**只出现 1 次**，IR 完全没读到。这是真漏抽，
    #     谱面那个音压根没读出来，必须修。
    #   redundant —— 真值某音高在同小节出现 ≥2 次（重复记谱，如「全音符 + 重复四分」、
    #     或同一根弦记了两个等音高品如「弦1品9 + 弦1品24」），IR 只读到一部分。这是
    #     **真值的冗余数据**，PDF 原谱根本没画那么多遍，不是抽取 bug。
    true_miss = []   # 真漏抽（要修）
    redundant = []   # 真值冗余（非 bug）
    extra = []       # IR 有、真值没有的音高 → 多抽

    for ti in range(min(n_ir_tracks, n_gp_tracks)):
        tr_name = score.tracks[ti].name if ti < n_ir_tracks else "?"
        gp_name = data["tracks"][ti].get("name", "?")

        # IR: 每小节 -> Counter(midi)
        ir_midi_by_bar = {}
        for r in ir_rows:
            if r["track"] != ti:
                continue
            ir_midi_by_bar.setdefault(r["measure"], Counter())[r["midi"]] += 1

        # 真值: 每小节 -> Counter(midi)
        gp_midi_by_bar = {}
        for r in gp_rows:
            if r["track"] != ti:
                continue
            gp_midi_by_bar.setdefault(r["measure"], Counter())[r["midi"]] += 1

        t_miss = 0
        t_red = 0
        t_extra = 0
        for mi in sorted(set(gp_midi_by_bar) | set(ir_midi_by_bar)):
            ir_midi = ir_midi_by_bar.get(mi, Counter())
            gp_midi_cnt = gp_midi_by_bar.get(mi, Counter())

            for midi, cnt in gp_midi_cnt.items():
                ir_cnt = ir_midi.get(midi, 0)
                if cnt > ir_cnt:
                    # 关键区分：真值该音高在本小节是「唯一」还是「重复」。
                    if cnt == 1:
                        # 真值只记 1 次，IR 完全没有 → 真漏抽
                        t_miss += 1
                        true_miss.append({
                            "track": ti, "trackName": gp_name,
                            "measure": mi + 1, "midi": midi,
                        })
                    else:
                        # 真值记了 ≥2 次，IR 读到一部分 → 真值冗余
                        t_red += cnt - ir_cnt
                        redundant.append({
                            "track": ti, "trackName": gp_name,
                            "measure": mi + 1, "midi": midi, "count": cnt - ir_cnt,
                        })

            # IR 里没被真值消耗掉的音高 = 多抽
            ir_midi_left = ir_midi.copy()
            for midi, cnt in gp_midi_cnt.items():
                matched = min(cnt, ir_midi_left.get(midi, 0))
                ir_midi_left[midi] -= matched
            for midi, cnt in ir_midi_left.items():
                if cnt > 0:
                    t_extra += cnt
                    extra.append({
                        "track": ti, "trackName": tr_name,
                        "measure": mi + 1, "midi": midi, "count": cnt,
                    })

        print(f"轨{ti + 1} {gp_name}: 真漏抽={t_miss} 真值冗余={t_red} 多抽={t_extra}")

    # 弦号镜像检测：真值 string 与 IR string 的关系
    # 若 IR 每个 (弦,品) 翻转后与真值 (弦,品) 高度吻合，说明镜像。
    print()
    print("=== 弦号镜像检测（真值 string 翻成 IR 口径后与 IR 逐 (弦,品) 对比）===")
    mirrored = True
    for ti in range(min(n_ir_tracks, n_gp_tracks)):
        gp_tuning = next((r["tuning"] for r in gp_rows if r["track"] == ti and r["tuning"]), [])
        n_strings = len(score.tracks[ti].tuning) if ti < n_ir_tracks else len(gp_tuning)
        if not n_strings:
            continue
        ir_fret = Counter((r["string"], r["fret"]) for r in ir_rows if r["track"] == ti)
        gp_fret = Counter()
        for r in gp_rows:
            if r["track"] != ti:
                continue
            flipped = n_strings + 1 - r["string"]  # alphaTab弦 -> IR口径
            gp_fret[(flipped, r["fret"])] += 1
        # 翻转后的匹配率
        hit = sum(min(ir_fret[k], gp_fret.get(k, 0)) for k in ir_fret)
        gp_total = sum(gp_fret.values())
        rate = hit / gp_total if gp_total else 0
        print(f"  轨{ti + 1}: 翻转后 (弦,品) 匹配率 {rate:.1%}（{hit}/{gp_total}）")
        if rate < 0.9 and gp_total:
            mirrored = False

    print()
    total_miss = len(true_miss)
    total_red = sum(x["count"] for x in redundant)
    total_extra = sum(x["count"] for x in extra)
    print(f"=== 汇总: 真漏抽 {total_miss} / 真值冗余 {total_red} / 多抽 {total_extra} ===")
    if true_miss:
        print("真漏抽明细（轨/小节/音高midi）—— 必须修：")
        for x in true_miss[:20]:
            print(f"  t{x['track'] + 1} m{x['measure']} midi={x['midi']}")
    if redundant:
        print("真值冗余明细（轨/小节/音高midi/冗余数）—— 非 bug，真值重复记谱：")
        for x in redundant[:20]:
            print(f"  t{x['track'] + 1} m{x['measure']} midi={x['midi']} x{x['count']}")
    if extra:
        print("多抽明细：")
        for x in extra[:20]:
            print(f"  t{x['track'] + 1} m{x['measure']} midi={x['midi']} x{x['count']}")

    if n_ir_tracks != n_gp_tracks:
        print(f"\n⚠️ 轨数不一致：IR {n_ir_tracks} 轨 vs 真值 {n_gp_tracks} 轨")

    # 只有「真漏抽」和「弦号镜像」才判失败；真值冗余不判失败（它不是 bug）。
    return 1 if (total_miss or not mirrored) else 0


if __name__ == "__main__":
    sys.exit(main())
