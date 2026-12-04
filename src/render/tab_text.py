"""把 ScoreIR 反向打印成 ASCII 六线谱。

作用不是"输出格式"，而是**验收**：不改任何代码，肉眼就能看出
"抽出来的谱面到底像不像原谱"。比直接读 JSON 高效得多。
"""
from __future__ import annotations

from scoreir.model import PPQ, Score

GRID = PPQ // 4  # 十六分音符为一格


def render_score(score: Score, measures_per_row: int = 2) -> str:
    if not score.tracks:
        return "(empty)"
    track = score.tracks[0]
    strings = len(track.tuning)
    labels = ["e", "B", "G", "D", "A", "E", "B", "F#"][:strings]
    out: list[str] = []

    for start in range(0, len(track.measures), measures_per_row):
        chunk = track.measures[start : start + measures_per_row]
        grids = []
        for m in chunk:
            slots = max(1, m.expected_ticks // GRID)
            colw = 3
            cells = [[" "] * slots for _ in range(strings)]
            for b in m.beats:
                idx = int(round(b.start_tick / GRID))
                if idx >= slots:
                    continue
                for n in b.notes:
                    txt = "x" if n.fret is None else str(n.fret)
                    for k, ch in enumerate(txt[: colw - 1]):
                        if idx + k < slots:
                            cells[n.string - 1][idx + k] = ch
            grids.append(cells)

        header_parts = []
        for m in chunk:
            body_w = max(1, m.expected_ticks // GRID) * 3
            header_parts.append(f"m{m.index}".ljust(body_w))
        out.append("  " + "|".join(header_parts))
        for si in range(strings):
            parts = []
            for cells in grids:
                body = "".join(c.ljust(3) for c in cells[si])
                parts.append(body)
            line = f"{labels[si]}|" + "|".join(parts) + "|"
            out.append(line)
        out.append("")
    return "\n".join(out)
