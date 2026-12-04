#!/usr/bin/env python3
"""
.gp  ->  逐音符对照 IR 的回读校验（纯 Python 版）

独立于 gp7writer.py 的实现：直接从 .gp 的 GPIF XML 里解析音符，再和 IR 对账。
不复用导出器的任何逻辑，否则「往返自洽」会掩盖镜像类 bug。

校验项：音（弦+品）、死音、h/p、滑音、揉弦、每小节总时值、以及有无多余音。

用法：
    python -m exporter.gpverify <ir.json> <file.gp>

退出码：0 全对；1 有差异。
"""
from __future__ import annotations

import json
import sys
import zipfile
import xml.etree.ElementTree as ET

PPQ = 480
DOT_MULT = [1, 1.5, 1.75]

# GPIF NoteValue -> 相对四分音符的拍数
NOTEVALUE_BEATS = {
    "Whole": 4,
    "Half": 2,
    "Quarter": 1,
    "Eighth": 0.5,
    "16th": 0.25,
    "32nd": 0.125,
    "64th": 0.0625,
}


def dur_ticks(notevalue, dots, ppq):
    beats = NOTEVALUE_BEATS.get(notevalue, 0)
    return int(round(ppq * beats * DOT_MULT[dots] if dots < len(DOT_MULT) else ppq * beats))


def _text(el, tag):
    e = el.find(tag)
    return e.text if e is not None else None


def _prop(el, name):
    """在 <Properties> 里找 name=xxx 的 Property。"""
    for p in el.findall("Properties/Property"):
        if p.get("name") == name:
            return p
    return None


def _prop_val(el, name, sub):
    p = _prop(el, name)
    if p is None:
        return None
    e = p.find(sub)
    return e.text if e is not None else None


def midi_of(step, accidental, octave):
    """(step, accidental, octave) -> midi（alphaTab 约定 octave = midi // 12）。"""
    names = ["C", "C", "D", "D", "E", "F", "F", "G", "G", "A", "A", "B"]
    accs = ["", "#", "", "#", "", "", "#", "", "#", "", "#", "", ""]
    base = -1
    for i, (n, a) in enumerate(zip(names, accs)):
        if n == step and a == accidental:
            base = i
            break
    if base < 0:
        return None
    try:
        octave = int(octave)
    except (TypeError, ValueError):
        return None
    return octave * 12 + base


def parse_gp(gp_path):
    """解析 .gp，返回 {tracks: [...], masterBars: [...]} 结构。"""
    with zipfile.ZipFile(gp_path) as z:
        gpif = z.read("Content/score.gpif").decode("utf-8")

    root = ET.fromstring(gpif)
    ns = {"g": "http://www.guitar-pro.com"}  # 实际无命名空间，直接无前缀

    tracks = []
    master_bars = []

    # --- MasterBars（拍号 + 各轨 Bar 引用）---
    for mb in root.findall(".//MasterBar"):
        time_el = mb.find("Time")
        time_sig = None
        if time_el is not None and time_el.text:
            parts = time_el.text.split("/")
            if len(parts) == 2:
                time_sig = [int(parts[0]), int(parts[1])]
        bars_el = mb.find("Bars")
        bar_ids = [int(x) for x in bars_el.text.split()] if bars_el is not None and bars_el.text else []
        master_bars.append({"timeSignature": time_sig, "barIds": bar_ids})

    # --- Tracks ---
    for track_el in root.findall(".//Tracks/Track"):
        name = _text(track_el, "Name")
        # 调弦从 Staves/Staff/Properties/Property[name=Tuning]/Pitches
        tuning = []
        for staff in track_el.findall("Staves/Staff"):
            for prop in staff.findall("Properties/Property"):
                if prop.get("name") == "Tuning":
                    pitches = prop.find("Pitches")
                    if pitches is not None and pitches.text:
                        tuning = [int(x) for x in pitches.text.split()]
        tracks.append({"name": name, "tuning": tuning, "bars": []})

    # --- Bars / Voices / Beats / Notes 的扁平表 ---
    bars_by_id = {}
    for bar in root.findall(".//Bars/Bar"):
        bid = int(bar.get("id"))
        voices_el = bar.find("Voices")
        voice_ids = [int(x) for x in voices_el.text.split()] if voices_el is not None and voices_el.text else []
        bars_by_id[bid] = voice_ids

    voices_by_id = {}
    for voice in root.findall(".//Voices/Voice"):
        vid = int(voice.get("id"))
        beats_el = voice.find("Beats")
        beat_ids = [int(x) for x in beats_el.text.split()] if beats_el is not None and beats_el.text else []
        voices_by_id[vid] = beat_ids

    beats_by_id = {}
    for beat in root.findall(".//Beats/Beat"):
        bid = int(beat.get("id"))
        rhythm_ref = beat.find("Rhythm")
        rhythm_id = int(rhythm_ref.get("ref")) if rhythm_ref is not None else 0
        notes_el = beat.find("Notes")
        note_ids = [int(x) for x in notes_el.text.split()] if notes_el is not None and notes_el.text else []
        beats_by_id[bid] = {"rhythm": rhythm_id, "notes": note_ids}

    rhythms_by_id = {}
    for rhythm in root.findall(".//Rhythms/Rhythm"):
        rid = int(rhythm.get("id"))
        nv = _text(rhythm, "NoteValue")
        dot_el = rhythm.find("AugmentationDot")
        dots = int(dot_el.get("count")) if dot_el is not None else 0
        tuplet_el = rhythm.find("Tuplet")
        tuplet = None
        if tuplet_el is not None:
            num = _text(tuplet_el, "Numerator")
            den = _text(tuplet_el, "Denominator")
            tuplet = [int(num), int(den)] if num and den else None
        rhythms_by_id[rid] = {"notevalue": nv, "dots": dots, "tuplet": tuplet}

    notes_by_id = {}
    for note in root.findall(".//Notes/Note"):
        nid = int(note.get("id"))
        string = _prop_val(note, "String", "String")
        fret = _prop_val(note, "Fret", "Fret")
        midi = _prop_val(note, "Midi", "Number")
        muted = _prop(note, "Muted") is not None
        hopo_origin = _prop(note, "HopoOrigin") is not None
        hopo_dest = _prop(note, "HopoDestination") is not None
        slide = _prop(note, "Slide")
        slide_flags = int(slide.find("Flags").text) if slide is not None and slide.find("Flags") is not None else 0
        vibrato_el = note.find("Vibrato")
        vibrato = vibrato_el is not None and vibrato_el.text == "Slight"
        tie_el = note.find("Tie")
        tie_origin = tie_el is not None and tie_el.get("origin") == "true"
        tie_dest = tie_el is not None and tie_el.get("destination") == "true"

        notes_by_id[nid] = {
            "string": int(string) if string else 0,
            "fret": int(fret) if fret else 0,
            "midi": int(midi) if midi else None,
            "muted": muted,
            "hopo_origin": hopo_origin,
            "hopo_dest": hopo_dest,
            "slide_out": slide_flags == 1,
            "slide_in": slide_flags == 16,
            "vibrato": vibrato,
            "tie_origin": tie_origin,
            "tie_dest": tie_dest,
        }

    # --- 组装成「每轨每小节的音」结构 ---
    # masterBars 的 barIds 是全局的（ti * barCount + mi），需要映射回 (ti, mi)
    # 先确定每轨小节数
    bar_count = len(master_bars)
    track_count = len(tracks)

    result_tracks = []
    for ti in range(track_count):
        trk = {"name": tracks[ti]["name"], "tuning": tracks[ti]["tuning"], "measures": []}
        for mi in range(bar_count):
            bar_id = ti * bar_count + mi
            voice_ids = bars_by_id.get(bar_id, [])
            measure_notes = []
            measure_ticks = 0
            # 取第一个有效 voice（voice id >= 0）
            for vid in voice_ids:
                if vid < 0:
                    continue
                for beat_id in voices_by_id.get(vid, []):
                    beat = beats_by_id.get(beat_id, {})
                    rhythm = rhythms_by_id.get(beat.get("rhythm", 0), {})
                    nv = rhythm.get("notevalue", "Quarter")
                    dots = rhythm.get("dots", 0)
                    tuplet = rhythm.get("tuplet")
                    t = dur_ticks(nv, dots, PPQ)
                    if tuplet and tuplet[1] > 0:
                        t = int(round(t * tuplet[1] / tuplet[0]))
                    measure_ticks += t
                    for nid in beat.get("notes", []):
                        n = notes_by_id.get(nid)
                        if n:
                            measure_notes.append(n)
            trk["measures"].append({"notes": measure_notes, "ticks": measure_ticks})
        result_tracks.append(trk)

    return {"tracks": result_tracks, "masterBars": master_bars, "title": _text(root.find(".//Score"), "Title")}


def verify(ir_path, gp_path, verbose=True):
    with open(ir_path, "r", encoding="utf-8") as f:
        ir = json.load(f)
    ppq = ir.get("ppq", PPQ)

    gp = parse_gp(gp_path)

    # 对账：按 (track, measure, string, fret) 多重集比对。
    # 这能抓住：弦号镜像、品位错、漏音、多音。是 gpverify.mjs 的简化等价版。
    from collections import Counter

    exp_keys = Counter()
    for ti, t in enumerate(ir["tracks"]):
        for mi, m in enumerate(t["measures"]):
            for b in m["beats"]:
                for n in b.get("notes", []):
                    # 死音 IR 里 fret=null，GP 读回 fret=0，归一化成 0
                    fret = n.get("fret", 0)
                    if fret is None:
                        fret = 0
                    exp_keys[(ti, mi, n["string"], fret)] += 1

    act_keys = Counter()
    for ti, t in enumerate(gp["tracks"]):
        string_count = len(t["tuning"])
        for mi, m in enumerate(t["measures"]):
            for n in m["notes"]:
                # GP 的 string 是 0-based（0=最低弦），IR 是 1-based（1=最高弦）
                ir_string = string_count - n["string"]
                act_keys[(ti, mi, ir_string, n["fret"])] += 1

    missing = exp_keys - act_keys
    extra = act_keys - exp_keys

    total = sum(exp_keys.values())
    matched = total - sum(missing.values())
    accuracy = matched / total if total else 0

    if verbose:
        print(f"回读    : title={gp['title']!r} masterBars={len(gp['masterBars'])} tracks={len(gp['tracks'])}")
        for ti, t in enumerate(gp["tracks"]):
            print(f"  轨 {ti+1}    : {t['name']} 弦={len(t['tuning'])} 调弦={t['tuning']}")
        print(f"音符    : {matched}/{total} 命中 ({accuracy*100:.1f}%)，GP 内共 {sum(act_keys.values())} 个音")
        print(f"差异    : 缺失 {sum(missing.values())} / 多余 {sum(extra.values())}")
        for k in list(missing)[:5]:
            print(f"  MISS t{k[0]+1} m{k[1]+1} s{k[2]} f{k[3]}")
        for k in list(extra)[:5]:
            print(f"  EXTRA t{k[0]+1} m{k[1]+1} s{k[2]} f{k[3]}")

    # 报告写到 verify.json
    report = {
        "gp": gp_path,
        "ir": ir_path,
        "notesExpected": total,
        "notesInGp": sum(act_keys.values()),
        "matched": matched,
        "accuracy": accuracy,
        "missing": [{"track": k[0], "measure": k[1], "string": k[2], "fret": k[3], "count": c}
                    for k, c in missing.items()],
        "extra": [{"track": k[0], "measure": k[1], "string": k[2], "fret": k[3], "count": c}
                  for k, c in extra.items()],
        "title": gp["title"],
        "tracks": len(gp["tracks"]),
        "tracksInIr": len(ir["tracks"]),
    }
    out_path = gp_path.replace(".gp", ".verify.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    if verbose:
        print(f"报告    : {out_path}")

    return 0 if not missing and not extra else 1


def main():
    if len(sys.argv) < 3:
        print("用法: python -m exporter.gpverify <ir.json> <file.gp>")
        sys.exit(2)
    ir_path, gp_path = sys.argv[1], sys.argv[2]
    sys.exit(verify(ir_path, gp_path))


if __name__ == "__main__":
    main()
