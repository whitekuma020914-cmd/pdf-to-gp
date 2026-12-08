"""A 类（矢量 + 文字层）PDF -> ScoreIR 的主流程。

一条链：绘图指令 -> 谱表骨架 -> 字符 -> 品位数字 -> 弦/拍列 -> 时值推断
        -> 小节装配 -> 约束修复 -> 校验
"""
from __future__ import annotations

from pathlib import Path

import pymupdf

from scoreir.model import (
    PPQ,
    STANDARD_TUNING,
    Beat,
    Issue,
    Measure,
    Note,
    Rest,
    Score,
    Track,
    validate,
)
from .layout import (
    BEAM_BAND,
    Blob,
    StaffGeometry,
    analyse,
    beam_levels,
    collect_blobs,
    rhythm_beams as _pick_beams,
    rhythm_beams_above,
    tie_arcs,
)
from .timesig import detect_time_sigs, fill_time_signatures, pick_mark
from .systems import TrackColumn, group_systems, plan_page
from .symbols import (
    attach_techniques,
    assign_strings,
    chars_in_staff,
    cluster_columns,
    detect_dots,
    detect_dot_blobs,
    detect_flag_chars,
    detect_flags,
    detect_noteheads,
    detect_rect_rests,
    detect_rests,
    detect_triplets,
    merge_digits,
)
from .text import Char, read_chars

STEM_TOL = 9.0  # 符干相对数字中心的水平容差
BEAM_TOL = 4.0  # 符梁相对符干顶端的纵向容差

# 调弦必须跟随谱表弦数。导出层的 stringCount 直接取 tuning 数组的长度：
# 四弦贝斯谱若沿用六弦吉他调弦，整份谱会导出成 6 弦，音高错两个八度以上，
# 而品位/弦号看起来还是对的（最难发现的那类错）。
BASS_TUNING = {
    4: [43, 38, 33, 28],  # G2 D2 A1 E1
    5: [43, 38, 33, 28, 23],  # 五弦贝斯，低音 B0
}
TUNING_LABEL = {
    3: "三弦（按吉他最高三弦处理）",
    4: "四弦贝斯标准调弦 G-D-A-E",
    5: "五弦贝斯标准调弦 G-D-A-E-B",
    6: "六弦吉他标准调弦 E-A-D-G-B-E",
}


def rhythm_beams(tab, blobs, stems=None) -> list[tuple[float, float]]:
    """这一行谱表的符梁范围（纯数字 TAB 的时值只能从这里借）。

    梁在上方还是下方由符干朝向决定，见 `layout.rhythm_beams`。
    """
    return _pick_beams(tab, blobs, stems)


def tuning_for(string_count: int) -> list[int]:
    if string_count in BASS_TUNING:
        return list(BASS_TUNING[string_count])
    return list(STANDARD_TUNING[:string_count])


def _find_stem(geo: StaffGeometry, token) -> object | None:
    """找属于这个数字的符干。

    用两个几何条件而不是"固定偏移量"：
      1. 符干的一端必须贴近数字（16pt 内）—— 符干总是从符号上长出来的
      2. 符干的 x 落在数字右侧一带 —— 排除左侧邻弦的符干
    这样换字体、换字号、两位数品位都不会失效。
    """
    best, best_d = None, 1e9
    for s in geo.stems:
        sx = (s.x0 + s.x1) / 2
        lo, hi = min(s.y0, s.y1), max(s.y0, s.y1)
        near = min(abs(lo - token.cy), abs(hi - token.cy))
        if near > 16:
            continue
        if not (token.x0 - 5 <= sx <= token.x1 + 13):
            continue
        d = abs(sx - (token.x1 + 1.5))
        if d < best_d:
            best, best_d = s, d
    return best


def _beam_y_at(beam, x: float) -> float:
    """求斜符梁在给定 x 处的高度——斜梁跨弦连线时两端 y 不同。"""
    if abs(beam.x1 - beam.x0) < 1e-6:
        return beam.y0
    t = (x - beam.x0) / (beam.x1 - beam.x0)
    return beam.y0 + t * (beam.y1 - beam.y0)


def _beam_count(geo: StaffGeometry, stem) -> int:
    """数符干末端的符梁条数：1 条 = 八分，2 条 = 十六分。

    关键细节：一条长符梁在 PDF 里往往被画成多段首尾相接的线段
    （每个音符一段），不先去重就会把"一条梁"数成"两条"，
    时值直接从八分错成十六分。
    """
    if stem is None:
        return 0
    lo, hi = min(stem.y0, stem.y1), max(stem.y0, stem.y1)
    sx = (stem.x0 + stem.x1) / 2
    ys: list[float] = []
    for b in geo.beams:
        if not (min(b.x0, b.x1) - 1 <= sx <= max(b.x0, b.x1) + 1):
            continue
        yb = _beam_y_at(b, sx)
        if abs(yb - lo) <= BEAM_TOL or abs(yb - hi) <= BEAM_TOL:
            ys.append(yb)
    if not ys:
        return 0
    ys.sort()
    clusters = 1
    for a, b2 in zip(ys, ys[1:]):
        if b2 - a > 2.0:  # 2pt 以内视作同一条梁
            clusters += 1
    return clusters


def _infer_ticks(geo: StaffGeometry, token) -> tuple[int, float, str]:
    """由符干/符梁几何推断时值。返回 (ticks, 信度, 依据)。"""
    stem = _find_stem(geo, token)
    if stem is None:
        # 无符干：全音符与二分音符在 TAB 视图里无法区分 —— 这是 TAB-only 的固有信息损失
        return PPQ, 0.35, "stemless"
    beams = _beam_count(geo, stem)
    if beams >= 2:
        return PPQ // 4, 0.85, "beamed2"
    if beams == 1:
        return PPQ // 2, 0.9, "beamed1"
    return PPQ, 0.8, "stem"


def _mark_triplet(measure: Measure, mark, staff) -> None:
    """把「3」标记覆盖的 3 个等时值音标成 tuplet (3,2)。

    三连音的结构约束：3 个音、时值相等、彼此相邻（start_tick 连续）。缺一不可 ——
    光有一个「3」落在谱表上方，但下面的音不是 3 个、或不等时值，就宁可不动
    （可能是别的数字误入，比如把谱表上方的指法数字当成了连音标记）。

    时值换算：三连音 = 3 个音占 2 个单位时值。抽取层先按符梁层数给成 base
    （十六分 120 / 八分 240 / 四分 480），标成 tuplet 后每个音的实际时值 =
    base × 2/3（十六分三连音 80、八分三连音 160、四分三连音 320）。改 Note.ticks
    和 Beat.ticks 的同时，要同步 start_tick（3 个音各缩 base/3，时间轴才连续）。
    """
    notes_beats = [b for b in measure.beats if b.rest is None and b.notes]
    if len(notes_beats) < 3:
        return

    # 「3」标记必须落在**本小节**的 x 范围内。`detect_triplets` 是对整条谱表
    # 一次性返回所有三连音标记，调用方会对每个小节都跑一遍 `_mark_triplet`；
    # 不拦的话，m92 的「3」会顺着 x 距离误配到 m99 的音（两个小节各自都有
    # 3 个等时值音，x 又凑巧接近）。小节 bbox 是 (mx0, _, mx1, _)。
    if measure.bbox is not None:
        mx0, _, mx1, _ = measure.bbox
        if not (mx0 - 2 <= mark.cx <= mx1 + 2):
            return

    def _bx(b):
        xs = [n.bbox[0] + (n.bbox[2] - n.bbox[0]) / 2 for n in b.notes if n.bbox]
        return sum(xs) / len(xs) if xs else None

    # 定位中间音：x 最接近 mark.cx 的 beat（「3」画在 3 个音正中间上方）
    middle_idx = None
    best_dx = staff.spacing * 1.5
    for i, b in enumerate(notes_beats):
        bx = _bx(b)
        if bx is None:
            continue
        dx = abs(bx - mark.cx)
        if dx < best_dx:
            best_dx = dx
            middle_idx = i
    if middle_idx is None or middle_idx < 1 or middle_idx > len(notes_beats) - 2:
        return
    grp = notes_beats[middle_idx - 1 : middle_idx + 2]
    # 三个音必须等时值
    base = grp[0].ticks
    if not (grp[0].ticks == grp[1].ticks == grp[2].ticks):
        return
    # 只认十六分（base=120）、八分（base=240）、四分（base=480）三连音。
    # 真稿《グッドバイ》m89-98 是四分三连音（480→320）；狗尿馆 m31 是十六分三连音
    # （120→80，alphaTab 语义 nominal × denominator/numerator = ×2/3，已从源码
    # `MidiUtils.applyTuplet` 证实，无 4/3 系数）。三十二分等更短的留待真稿再放。
    if base not in (PPQ // 4, PPQ // 2, PPQ):
        return
    # 相邻性：三个音的 start_tick 必须连续（中间没有休止/别的音插进来）
    if not (
        grp[1].start_tick == grp[0].start_tick + base
        and grp[2].start_tick == grp[1].start_tick + base
    ):
        return
    # 实际时值 = base × 2/3（十六分 120→80、八分 240→160、四分 480→320）
    actual = base * 2 // 3
    for b in grp:
        b.tuplet = (3, 2)
        b.ticks = actual
        for n in b.notes:
            n.ticks = actual
    # 三个音的 start_tick 各缩：第 2 个缩 base/3，第 3 个缩 2·base/3
    for k, b in enumerate(grp):
        b.start_tick -= (base - actual) * k
    # 后面所有 beat 的 start_tick 前移 (base*3 - actual*3) = base
    shift = base * 3 - actual * 3
    for b in measure.beats:
        if b.start_tick > grp[-1].start_tick:
            b.start_tick -= shift
    measure.beats.sort(key=lambda b: b.start_tick)


def _staff_measures(
    geo: StaffGeometry,
    page_no: int,
    all_chars,
    all_blobs,
    noteheads,
) -> tuple[list[Measure], dict[str, int]]:
    """把**一条谱表**切成小节。

    单独抽出来是多轨装配的前提：一条谱表的小节必须能独立产出，才能按"系统 × 轨"
    重新编排；否则小节号只能沿着谱表顺序累加，一页多条谱表就必然串轨。
    """
    staff = geo.staff
    chars = chars_in_staff(all_chars, staff)
    beams = rhythm_beams(staff, all_blobs, geo.stems)
    # 细描边符梁（stroke width ≈ 1.0，如《01 狗尿馆》十六分三连音的双层梁）不是
    # 填充块，`rhythm_beams` 收不到。它们已经由 `analyse` 收进 `geo.beams`
    # （谱表上方的横向短线，见 layout.analyse 的符梁收集），这里把它们转成
    # Blob 合并进 `beams`，让纯数字 TAB 的 `beam_levels` 也能数到层数。
    # 只收**谱表上方**的（cy < y_top - 2）：谱表内的 geo.beams 是加粗符梁，
    # 已在有符干路径（_beam_count）用掉，这里不重复。
    for s in geo.beams:
        cy = (s.y0 + s.y1) / 2
        # 只收有厚度的细描边**符梁**。纯水平细线（y0≈y1，转成 Blob 后 height≈0）
        # 是**三连音括线**（「3」标记下方的方括号），不是符梁 —— 实测《01 狗尿馆》
        # m31 十六分三连音：真正的符梁是填充块（h≈3.2），而 cy 离符干顶端 10pt+
        # 的细描边水平短线（width≈1.03）配上下方短竖线构成三连音方括号，混进
        # beams 会让 `beam_levels` 多算一层（十六分数成三十二分）。
        bl = Blob(s.x0, s.y0, s.x1, s.y1, curved=False)
        if cy < staff.y_top - 2 and s.length >= 2 and bl.height >= 1.5:
            beams.append(bl)
    counts = {
        "dropped": 0,
        "beam_notes": 0,
        "tied_notes": 0,
        "tied_arcs": 0,
        "empty_bars": 0,
    }

    # 拍号在每条谱表的**开头**和**每次变拍号处**各画一次，只需传这一页的
    # 字符；用 chars_in_staff 会漏掉画在谱表外面上方的那种（实测 GPBravura
    # 18pt 的字形压在弦线上，但也见过画在首弦上方 20pt 的）。
    ts_marks = detect_time_sigs(all_chars, staff)

    # TAB 上方那条五线谱行里的**符头**。空心符头 = 二分/全音符，这是纯数字
    # TAB 里唯一能区分"四分还是二分"的证据：二分和四分在 TAB 上都是光秃秃
    # 一个数字，都没有符干，只能去五线谱看符头空不空（实测 U+E0A3 vs U+E0A4）。
    heads = [
        h
        for h in noteheads
        if staff.y_top - BEAM_BAND[1] <= h.y <= staff.y_top - BEAM_BAND[0]
    ]

    # 附点（augmentation dot，U+E1E7）：落在谱表内/下方符梁带的那些。x 用来
    # 把时值 ×1.5（见下面对每个音列的判据）。两条路径：字符字形 + 图形小圆
    # （《01 狗尿馆》的附点是填充小圆 blob，不是 SMuFL 字形）。
    dot_xs = detect_dots(all_chars, staff)
    for dx in detect_dot_blobs(all_blobs, staff):
        if not any(abs(dx - d) < staff.spacing * 0.4 for d in dot_xs):
            dot_xs.append(dx)
    dot_xs.sort()

    # 1) 数字 -> 品位记号 -> (弦, 记号)
    tokens = merge_digits(chars)
    bound = assign_strings(tokens, staff)
    counts["dropped"] = len(tokens) - len(bound)

    # 2) 按 x 聚成拍列，并把技巧标记挂上去
    columns = cluster_columns(bound)
    techs = attach_techniques(chars, columns, staff)

    # 符尾（flag）：单音八分/十六分的弯曲旗，不是符梁。符尾音符没有符梁，
    # `beam_levels` 数不出层数，会退化成四分 —— 用符尾 x 补判时值。返回 (x, levels)：
    # levels=1 单符尾（八分 240）、levels=2 双符尾（十六分 120）。
    # 两条路径：填充 blob + SMuFL 字符（GP 把旗画成 U+E240~E243 字形）。
    # 字符符尾的 y 带会落在相邻多个谱表内（如 y=642 同时命中 3 个谱表），
    # 所以按「x 最近音列」唯一分配，只把确实贴着本谱表音列的符尾收进来。
    flag_xs = detect_flags(all_blobs, staff)
    col_xs_all = [c["x"] for c in columns]
    flag_xs_by_col: dict[float, int] = {}
    for fx, lv in flag_xs:
        if not col_xs_all:
            break
        nearest = min(col_xs_all, key=lambda cx: abs(cx - fx))
        if abs(fx - nearest) <= staff.spacing * 1.2:
            flag_xs_by_col.setdefault(nearest, lv)
    for fx, lv in detect_flag_chars(all_chars, staff):
        if not col_xs_all:
            break
        nearest = min(col_xs_all, key=lambda cx: abs(cx - fx))
        # 符尾画在符干末端，x 通常贴在音列右侧 0~1.5 弦距内
        if 0 <= fx - nearest <= staff.spacing * 1.5:
            flag_xs_by_col.setdefault(nearest, lv)  # blob 路径优先（更早写入）
    flag_xs = [(x, lv) for x, lv in flag_xs_by_col.items()]

    # 2b) 休止符：谱面上真画出来的那些。它们和音符抢同一条时间轴，
    #     所以必须并进同一个序列按 x 排序，不能事后"补在缺口里"。
    #     两条识别路径并存：音乐字体字形（四分及更短）+ 实心矩形（全/二分）。
    rest_glyphs = detect_rests(chars, staff)
    for r in detect_rect_rests(all_blobs, staff, geo.stems):
        # 同一位置已经靠字形认出来了 -> 字形的依据更硬（码位是确定答案）
        if any(abs(r.cx - g.cx) < staff.spacing * 0.6 for g in rest_glyphs):
            continue
        rest_glyphs.append(r)
    events: list[dict] = [
        {"kind": "notes", "x": col["x"], "col": col} for col in columns
    ]
    events += [{"kind": "rest", "x": g.cx, "glyph": g} for g in rest_glyphs]

    # 附点归属做**全局唯一分配**：每个附点只归属「x 距离最近的那个音列」，
    # 而不是让每个音各自判断「附点是否落在自己右侧窗口」。后者会让一个附点
    # 同时命中相邻的两个音（十六分音 + 后一个附点八分挨得近时，附点 x 落在
    # 十六分音的右侧窗口内，两个音都被 ×1.5 —— 实测《帽子戏法》Guitar II m5
    # 第 4 音十六分被误加成 180）。唯一分配后，附点只会挂在真正挨着它的那个
    # 音上（附点画在它所属音符右侧 0~几 pt 处）。
    col_xs = [col["x"] for col in columns]
    dotted_col_xs: set[float] = set()
    for dx in dot_xs:
        if not col_xs:
            break
        nearest = min(col_xs, key=lambda cx: abs(cx - dx))
        # 附点必须落在所属音右侧（不能比音的 x 还左），且距离不过一两个弦距；
        # 否则这个附点不属于任何音（可能是五线谱附点残留或噪声）。
        if 0 <= dx - nearest <= staff.spacing * 1.5:
            dotted_col_xs.add(nearest)

    # 2c) 符梁连到了、但 TAB 上没有数字的位置 —— 那是前一个音的延续（tie）。
    #     真实谱的常见写法：一个音的时值跨两个八分位置，后半不重复写品位
    #     （只用连音弧，甚至什么都不画）。当成缺口补休止会让听感多一个停顿：
    #     这份贝斯谱每行第 2 小节末尾都有一处，合计 30 个多余的八分休止。
    #     判据是"符梁端点没有任何数字与之对应"，比认连音弧可靠 —— 弧和符梁的
    #     外接框几乎一样（15.8×2.1），但"梁在这、数字不在"是确定的事实。
    # 「梁端无数字」的 tie 判据只认**主梁**（连多个音的横向长梁），不认
    # **十六分短梁**（第二根梁，只连一个音的短块，w≈5.7）。短梁的端点天然
    # 不在任何数字正下方（它只覆盖一个符干，右端探出半个字符宽），会被误判成
    # 「延续音」，把那个十六分翻倍成八分（实测《01 狗尿馆》m5 起每个十六分
    # 单音都被 +120 溢出）。主梁 w≥10 才可能跨到「无数字的延续位置」。
    beam_ends = sorted({v for b in beams if b.width >= 10 for v in (b.x0, b.x1)})
    col_xs = [c["x"] for c in columns]
    # 梁端还必须有**本谱表自己的符干**：相邻谱表的梁在 x 上经常和本谱表的空档
    # 重合（实测《飞鱼转身》Guitar2 m110 的圈和弦没有梁，借用了上方 G1 的 16
    # 条梁，凭空多出 3 次 tie，把四分翻倍成全音符 1920）。符干已由 analyse 按
    # 「一端贴弦」归属，跨谱表的符干够不到本谱表的弦线，这里能干净挡掉。
    stem_xs = [(s.x0 + s.x1) / 2 for s in geo.stems]
    tie_xs = [
        e
        for e in beam_ends
        if staff.x0 - 2 <= e <= staff.x1 + 2
        and not any(abs(e - x) <= staff.spacing * 0.9 for x in col_xs)
        and any(abs(e - sx) <= 2.5 for sx in stem_xs)
    ]
    events += [{"kind": "tie", "x": x} for x in tie_xs]

    # 2d) tie 连音弧（curved 短弧）。语义和上面的「梁端无数字」不同：
    #     那条是「前半写数字、后半不写」的延续；这条是「写了数字 + 画了弧」，
    #     表示这个音**被 tie 到下一个位置**（真值「四分连全音符」就是 TAB 只写
    #     一个数字 + 一条弧）。它标记的是**弧左侧最近的那个音**，要把那个音
    #     延长到弧的右端（下一个小节线或下一个音）。
    arcs = tie_arcs(staff, all_blobs)
    # tie 弧是否「跨小节」，要等分桶后知道弧落在哪个小节、拿该小节右边界来判，
    # 所以这里只带上弧对象，cross 在事件循环里现算（见下）。
    #
    # 分桶键用弧**左端 x0** 而不是中心 cx：tie 弧语义上属于「左侧的音」，而
    # 跨小节的弧中心天然落在小节线附近（m23→24 的弧 cx=435.5 只比小节线 435.0
    # 右 0.5pt），按 cx 分桶会被误分到右侧小节，弧就找不到左侧的音可标记了
    # （实测帽子戏法 m23→24、m31→32 两处跨小节 tie 因此漏标）。
    events += [{"kind": "tie_arc", "x": a.x0, "arc": a} for a in arcs]
    events.sort(key=lambda e: e["x"])

    # 技巧按 columns 的下标存，并到 events 上要改一次索引
    for col_idx, col in enumerate(columns):
        col["tech"] = techs.get(col_idx, [])

    # 3) 小节切分
    measures = geo.measures
    buckets: list[list[dict]] = [[] for _ in measures]
    for ev in events:
        for mi, (mx0, mx1) in enumerate(measures):
            if mx0 - 1 <= ev["x"] < mx1:
                buckets[mi].append(ev)
                break

    out: list[Measure] = []
    for mi, evs in enumerate(buckets):
        mx0, mx1 = measures[mi]
        mark = pick_mark(ts_marks, mx0, mx1)
        measure = Measure(
            index=len(out) + 1,
            start_tick=0,
            time_sig=mark.sig if mark else (4, 4),
            time_sig_source=mark.source if mark else "default",
            bbox=(mx0, staff.y_top - 10, mx1, staff.y_bottom + 10),
        )
        cursor = 0
        for ev in evs:  # 已按 x 升序
            if ev["kind"] == "tie":
                # 延续前面的音：时值加到上一个拍上，不新增起音。
                # 目标时值取上一个拍的时值（tie 通常同值延续），但不能
                # 越过小节末尾 —— 否则后面的音会被挤出去。
                if not measure.beats or cursor >= measure.expected_ticks:
                    continue
                prev = measure.beats[-1]
                # 休止符不能被 tie 延长：前一个 beat 是休止符时，「梁端无数字」
                # 那个位置其实不是延续音，而是休止符旁边误判的符梁端点（常发生在
                # 拍号切换后、全/二分休止符紧跟符梁残留的地方）。硬延下去会让
                # beat.ticks 超过 rest.ticks，小节时值凭空多出来（实测帽子戏法
                # m58–60 因此超长 480）。
                if prev.rest is not None:
                    continue
                add = min(prev.ticks, measure.expected_ticks - cursor)
                prev.ticks += add
                for n in prev.notes:
                    n.ticks = prev.ticks
                cursor += add
                counts["tied_notes"] += 1
                continue

            if ev["kind"] == "tie_arc":
                # tie 连音弧：给「弧左侧最近的那个音」打标记。这里**不改时值**
                # —— 真值「四分连全音符」要延长到小节末，而 expected_ticks 此刻
                # 还是 default 4/4（拍号要等 fill_time_signatures 传播完才对）。
                # 延长放到 repair 阶段（见 repair_tie_arcs / repair_tie_across）。
                #
                # 注意：不能因为 cursor >= expected_ticks 就跳过 —— 跨小节 tie
                # 恰恰发生在「小节已经满拍」的时候（末尾音 tie 到下一小节），
                # 此刻 cursor 早就等于 expected 了。判断只看「有没有可标记的音」。
                if not measure.beats:
                    continue
                prev = measure.beats[-1]
                if prev.rest is None:
                    # 跨小节判定：弧右端 x1 到达或越过本小节右边界（mx1）。
                    # 两种画法都覆盖 —— 弧停在节线前（紧贴，x1≈mx1）和弧画过
                    # 节线（横跨，x1>mx1），都表示「音延续到下一小节开头」。
                    arc = ev["arc"]
                    cross = arc.x1 >= mx1 - 2.0
                    if cross:
                        prev.tie_across = True
                    else:
                        prev.tied = True
                    counts["tied_arcs"] += 1
                continue

            if ev["kind"] == "rest":
                g = ev["glyph"]
                beat = Beat(
                    start_tick=cursor,
                    ticks=g.ticks,
                    rest=Rest(
                        ticks=g.ticks,
                        source=g.origin,
                        confidence=g.confidence,
                        bbox=(g.x0, g.y0, g.x1, g.y1),
                        page=page_no,
                    ),
                    confidence=g.confidence,
                )
                measure.beats.append(beat)
                cursor += g.ticks
                continue

            col = ev["col"]
            ticks, dur_conf, _why = _infer_ticks(geo, col["notes"][0][1])
            _hold_chord = ""
            # 空心符头优先：它把时值写死在谱面上，比"符梁覆盖 = 八分"的
            # 间接推断硬得多。二分音符也常常被符梁覆盖（梁只表示"这一组"),
            # 所以这条必须排在符梁判据前面。
            hollow = next(
                (
                    h.quarters * PPQ
                    for h in heads
                    if h.quarters > 1
                    and abs(h.x - col["x"]) <= staff.spacing * 0.9
                ),
                None,
            )
            if hollow:
                ticks, dur_conf, _why = hollow, 0.85, "notehead_hollow"
            # 椭圆圈 + 延续弧线 = 长音和弦。这是谱面上「和弦持续」的硬证据：
            # 纯数字 TAB 里四分和全音符都只是光秃秃一个数字，无法区分，但被
            # 椭圆圈圈住 + 后面拖一条延续弧线，就明确是长音。这里**只打标记、
            # 不给整小节时值** —— 因为此刻 measure.expected_ticks 还是默认 4/4
            # 的 1920（拍号要等 fill_time_signatures 传播完才正确），直接
            # `min(whole, expected)` 会把 3/4 小节的「附点二分」长音错算成全音符
            # 1920（实测《帽子戏法》Guitar I m50–52）。时值交给 repair_hold_chords
            # 在拍号传播后按 expected_ticks 填满。
            elif geo.ellipses and any(
                abs(e - col["x"]) <= staff.spacing * 1.2 for e in geo.ellipses
            ):
                ticks, dur_conf = PPQ, 0.82
                _why = "ellipse_chord"
                _hold_chord = "hold"
                counts["beam_notes"] += 1
            # 无延续弧的椭圆圈。它可能是短拍号（3/4、3/8）下的整小节长音
            # （附点二分/附点四分），也可能是琶音圈。此刻 expected_ticks 还是
            # 默认 4/4（变拍号谱的拍号标记只在变化点画，这个系统拿不到），
            # 无法用拍号判断，所以只打 "plain" 标记、ticks 暂记四分，交给
            # repair_hold_chords 在拍号传播后按「短拍号才当长音」精判。
            elif geo.plain_ellipses and any(
                abs(e - col["x"]) <= staff.spacing * 1.2 for e in geo.plain_ellipses
            ):
                ticks, dur_conf = PPQ, 0.82
                _why = "ellipse_chord"
                _hold_chord = "plain"
                counts["beam_notes"] += 1
            # 本行没有符干时（纯数字 TAB），去上面的五线谱行看这个音有没有被符梁
            # 连起来：被覆盖 = 八分，没被覆盖 = 四分。
            #
            # 有符干也要查一遍：`geo.beams` 只收"加粗的细长线段"，真实稿里符梁
            # 常常是**实心多边形**（宽 30pt 的一整块），一条都收不到，于是每个音
            # 都按四分算 —— 5/4 的吉他轨一小节塞进 9–10 个"四分"，膨胀到 4320/4800
            # tick（实测 78 个小节超标）。而符梁块本身是按 x 覆盖算的，同一个
            # `beam_levels` 直接能用。
            elif _why in ("stemless", "stem"):
                # 梁盖住几层就多短：1 条 = 八分，2 条 = 十六分，3 条 = 三十二分。
                # 判据用「列的完整 x 范围」而非中心/单边：符梁对齐的是**符干**，
                # 而数字 bbox 中心和符干位置的偏差方向不稳定（两位数品位偏右、
                # 单数偏左）。用整列数字的最左 x0 到最右 x1 判「与梁重叠」，边缘音
                # （三连音组的首音/末音）才不会被误判「无梁」（实测《01 狗尿馆》m31）。
                col_x0 = min(tok.x0 for _, tok, _ in col["notes"])
                col_x1 = max(tok.x1 for _, tok, _ in col["notes"])
                levels = beam_levels(beams, col_x0, x1=col_x1) if beams else 0
                if levels >= 3:
                    ticks, dur_conf, _why = PPQ // 8, 0.6, "notation_beam3"
                elif levels == 2:
                    ticks, dur_conf, _why = PPQ // 4, 0.65, "notation_beam2"
                elif levels == 1:
                    ticks, dur_conf, _why = PPQ // 2, 0.7, "notation_beam"
                if levels:
                    counts["beam_notes"] += 1
                # 符尾（flag）兜底：没有梁（本行无梁，或有梁但这一列不在梁下），
                # 但这一列贴着弯曲符尾旗 —— 是「单音八分/十六分」而不是四分。
                # 单音符尾不跟前后连梁，`beam_levels` 数不出层数，按符尾 x 判。
                #
                # 两种情形都要接住：整行无梁（m77 行 beams=0），和有梁但被借来
                # 的邻谱表梁没盖住本音列（m81 行 beams=2 但第三音 levels=0）。
                # 旧版把兜底嵌在 `and beams` 分支内，前者读不出；只提到并列
                # elif 又会漏掉后者。统一放在同一分支、levels=0 时查 flag。
                elif flag_xs and any(
                    abs(fx - col["x"]) <= staff.spacing * 1.2 for fx, _ in flag_xs
                ):
                    flv = next(
                        lv
                        for fx, lv in flag_xs
                        if abs(fx - col["x"]) <= staff.spacing * 1.2
                    )
                    if flv >= 2:
                        ticks, dur_conf, _why = PPQ // 4, 0.6, "notation_flag2"
                    else:
                        ticks, dur_conf, _why = PPQ // 2, 0.65, "notation_flag"
            # 附点：音符右侧贴着 augmentationDot 时，时值 ×1.5。归属已在上面
            # 用「全局唯一分配」算好（dotted_col_xs），这里只查这个音列是否被
            # 分配到了附点 —— 不再让每个音独立判断「附点是否落在右侧窗口」，
            # 避免一个附点同时命中相邻两个音（十六分 120 被误加成 180）。
            # 只对「有符干的短音」（八分/十六分）加成 —— 全音符/二分附点极少
            # 见，且 hollow/ellipse 分支已按谱面写死时值，不该再 ×1.5。
            if _why in ("stem", "beamed1", "beamed2", "notation_beam", "notation_beam2", "notation_beam3", "notation_flag", "notation_flag2"):
                if col["x"] in dotted_col_xs:
                    ticks = ticks * 3 // 2
                    dur_conf, _why = min(dur_conf + 0.05, 0.95), "dotted"
            beat = Beat(start_tick=cursor, ticks=ticks, hold_chord=_hold_chord)
            for s, tok, dist in col["notes"]:
                str_conf = max(0.6, 1.0 - dist / staff.spacing * 0.5)
                if tok.text.lower() == "x":
                    fret, fret_conf = None, 0.9
                else:
                    fret = int(tok.text)
                    fret_conf = 1.0 if len(tok.text) == 1 else 0.92
                note = Note(
                    string=s,
                    fret=fret,
                    ticks=ticks,
                    tech=list(col.get("tech", [])),
                    confidence=round(str_conf * fret_conf * dur_conf, 3),
                    bbox=(tok.x0, tok.y0, tok.x1, tok.y1),
                    page=page_no,
                )
                beat.notes.append(note)
            beat.confidence = min((n.confidence for n in beat.notes), default=0.0)
            measure.beats.append(beat)
            cursor += ticks

        measure.beats.sort(key=lambda b: b.start_tick)

        # 三连音：把被「3」标记覆盖的 3 个等时值音标成 tuplet (3,2)，时值从
        # 八分（240）压成三连音的实际时值 160。必须放在 beat 全部落完之后 ——
        # 需要「连续 3 个音」的结构信息，单个 beat 时还不知道邻居是谁。
        # 注意用 all_chars 而非 chars：三连音「3」标记画在谱表**上方**，会被
        # chars_in_staff 的 y 范围（上下 0.7 弦距）过滤掉，detect_triplets 内部的
        # `cy < y_top` 判据会自己挡掉别的谱表的杂散数字。
        trip_marks = detect_triplets(all_chars, staff)
        for tm in trip_marks:
            _mark_triplet(measure, tm, staff)

        if not measure.beats:
            # 整小节一个事件都没有：真实稿里很常见（这段只有另一条吉他在弹，
            # 这一轨的 TAB 上就是空白）。按整小节休止落进 IR，并且**标明是推断的**
            # —— 空白既可能是"这一段不演奏"，也可能是"我们没读出来"，不能当成
            # 谱面证据。不补的话 R1 会给每个空小节报一次错（这份谱 141 小节里
            # 有 30 多个），把真正的错误淹掉。
            ticks = measure.expected_ticks
            measure.beats.append(
                Beat(
                    start_tick=0,
                    ticks=ticks,
                    rest=Rest(ticks=ticks, source="inferred", confidence=0.25),
                    confidence=0.25,
                )
            )
            counts["empty_bars"] += 1
        out.append(measure)

    return out, counts


def _placeholder_measures(ref: list[Measure]) -> list[Measure]:
    """为"这一轨在本系统没有谱表"补空小节。

    为什么必须补而不是跳过：导出层是按 `measures[mi]` 的位置写 masterBar 的。
    少写几小节不会报错，只会让这一轨从缺失处开始整体前移 —— 表现为"第 125 小节
    之后的吉他比贝斯早四拍"。补一个带整小节休止的空小节，位置就守住了。
    休止符来自推断（source=inferred、confidence 0.2），并打 placeholder 标记，
    让它和"谱面上真画了整小节休止"区分得开。
    """
    out: list[Measure] = []
    for m in ref:
        num, den = m.time_sig
        ticks = num * (4 * PPQ // den)
        out.append(
            Measure(
                index=len(out) + 1,
                start_tick=0,
                time_sig=m.time_sig,
                time_sig_source=m.time_sig_source,
                beats=[
                    Beat(
                        start_tick=0,
                        ticks=ticks,
                        rest=Rest(
                            ticks=ticks, source="inferred", confidence=0.2
                        ),
                        confidence=0.2,
                    )
                ],
                placeholder=True,
            )
        )
    return out


def parse_page(
    page: pymupdf.Page,
    page_no: int,
    columns_hint: list[TrackColumn] | None = None,
) -> tuple[list[Track], list[Issue], list[TrackColumn]]:
    """抽取一页 -> 若干轨（每轨只含本页的小节）+ 本页的列定义。

    与旧版的区别：不再把所有谱表的小节接成一条轨。先按"系统 × 轨"定位
    （见 systems.py 的三条判据），再让**每一轨**按系统顺序累积小节；某轨在某系统
    没有谱表时补空小节占位，保证各轨的小节数一致（导出层按位置写 masterBar）。
    """
    all_chars = read_chars(page)
    geos, skipped = analyse(page, page_no, chars=all_chars)
    issues: list[Issue] = []

    # 被判成五线谱而跳过的线组要报出来：真实吉他谱常是"标准谱 + TAB"成对，
    # 静默跳过会让人以为"这一页只有这么几小节"。
    for st, why in skipped:
        issues.append(
            Issue(
                code="staff_skipped_not_tab",
                severity="info",
                message=(
                    f"第 {page_no} 页有一组 {len(st.ys)} 线谱表按五线谱跳过"
                    f"（判据：{why}），其上的音符与休止符不会被抽取"
                ),
            )
        )

    if not geos:
        issues.append(
            Issue(
                code="no_staff_found",
                severity="error",
                message=f"第 {page_no} 页没找到 TAB 谱表，建议路由到栅格识别链",
            )
        )
        return [], issues, []

    all_blobs = collect_blobs(page)
    noteheads = detect_noteheads(all_chars, page_no)

    systems = group_systems(page_no, geos)
    columns, assign, plan_issues = plan_page(systems, all_chars, columns_hint)
    issues.extend(plan_issues)

    tracks: dict[str, Track] = {
        c.key: Track(
            name=c.name,
            tuning=tuning_for(c.string_count or len(STANDARD_TUNING)),
            column_key=c.key,
        )
        for c in columns
    }
    totals = {
        "dropped": 0,
        "beam_notes": 0,
        "tied_notes": 0,
        "tied_arcs": 0,
        "empty_bars": 0,
    }
    placeholder: dict[str, int] = {c.key: 0 for c in columns}
    real: dict[str, int] = {c.key: 0 for c in columns}

    for sys in systems:
        # 同一系统的小节线是共用的（判据 1 的另一种用法）：某条谱表的小节线没检出
        # （被和弦括号、数字打断到一条不剩）时，直接借同系统别的谱表的。不借的话
        # 那条谱表切不出任何小节，整轨在这一页就丢了 —— 实测第 14 页第一轨因此
        # 少 8 小节。
        donor = max(sys.staves, key=lambda g: len(g.barlines))
        if len(donor.barlines) >= 2:
            for g in sys.staves:
                if len(g.barlines) < 2:
                    g.barlines = list(donor.barlines)

        built: dict[str, list[Measure]] = {}
        for key, geo in assign[sys.index].items():
            ms, cnt = _staff_measures(geo, page_no, all_chars, all_blobs, noteheads)
            built[key] = ms
            for k, v in cnt.items():
                totals[k] += v

        # 占位小节的拍号/长度照抄本系统**任一**真实谱表 —— 同系统必然同拍号。
        # 整个系统一条有效小节都没切出来时没法补，只能跳过（并已在 plan 里报过）。
        ref = next((ms for ms in built.values() if ms), None)
        if ref is None:
            continue

        for col in columns:
            tr = tracks[col.key]
            ms = built.get(col.key)
            if not ms:
                if ms is not None:
                    issues.append(
                        Issue(
                            code="staff_no_measure",
                            severity="warning",
                            message=(
                                f"第 {page_no} 页 {col.name} 的谱表检出了但没切出小节，"
                                "已按同系统别轨的小节数补空小节"
                            ),
                        )
                    )
                ms = _placeholder_measures(ref)
                placeholder[col.key] += len(ms)
            else:
                real[col.key] += len(ms)
            for m in ms:
                m.index = len(tr.measures) + 1
                tr.measures.append(m)

    if totals["dropped"]:
        issues.append(
            Issue(
                code="token_off_string",
                severity="warning",
                message=f"有 {totals['dropped']} 个数字离弦线太远，未能绑定",
            )
        )
    if totals["tied_notes"]:
        issues.append(
            Issue(
                code="tied_notes_merged",
                severity="info",
                message=(
                    f"第 {page_no} 页有 {totals['tied_notes']} 处延续音"
                    "（符梁覆盖但 TAB 上没有数字），时值已并入前一个音"
                ),
            )
        )
    if totals["tied_arcs"]:
        issues.append(
            Issue(
                code="tie_arc_held",
                severity="info",
                message=(
                    f"第 {page_no} 页有 {totals['tied_arcs']} 处 tie 连音弧"
                    "（单音长音），时值已延长到小节末"
                ),
            )
        )

    for col in columns:
        if placeholder[col.key]:
            issues.append(
                Issue(
                    code="track_measures_placeholder",
                    severity="warning",
                    message=(
                        f"第 {page_no} 页 {col.name} 有 {placeholder[col.key]} 小节在原稿上"
                        "没检出对应谱表，已按空小节补齐以保持各轨对齐"
                        "（这些小节的内容缺失，不是休止）"
                    ),
                )
            )

    if totals["empty_bars"]:
        issues.append(
            Issue(
                code="empty_bar_as_rest",
                severity="info",
                message=(
                    f"第 {page_no} 页有 {totals['empty_bars']} 个小节在谱面上没有任何符号，"
                    "按整小节休止处理（推断，不是谱面证据）"
                ),
            )
        )

    # 整页都没有真实谱表的轨：**前面页面已经确立的轨要留**（否则它会从这一页起
    # 消失，导出时整体前移）；本页新冒出来又什么都没切到的轨才丢。
    hint_keys = {c.key for c in (columns_hint or [])}
    kept_cols = [c for c in columns if real[c.key] or c.key in hint_keys]
    dropped_tracks = [c.name for c in columns if c not in kept_cols]
    if dropped_tracks:
        issues.append(
            Issue(
                code="track_without_staff",
                severity="warning",
                message=(
                    f"第 {page_no} 页没有检出以下轨的谱表，本页不出这几轨："
                    + "、".join(dropped_tracks)
                ),
            )
        )
    return [tracks[c.key] for c in kept_cols], issues, kept_cols


def extract(pdf_path: str | Path) -> Score:
    path = Path(pdf_path)
    doc = pymupdf.open(str(path))
    score = Score(title=path.stem, page_count=doc.page_count, source=str(path))

    has_text = any(len(p.get_text("text").strip()) > 20 for p in doc)
    if not has_text:
        score.route = "raster"
        score.issues.append(
            Issue(
                code="no_text_layer",
                severity="error",
                message="该 PDF 没有文字层（扫描件/纯图形导出），需路由到栅格识别链",
            )
        )

    # 跨页合并靠 column_key（gtr1 / gtr2 / bass），不靠轨名 —— 第 7 页没印标签，
    # 只能叫 "Staff 1"，按名字合并会变成两条不同的轨。
    merged: dict[str, Track] = {}
    order: list[str] = []
    label_names: dict[str, str] = {}
    hint: list[TrackColumn] | None = None
    string_votes: dict[str, dict[int, int]] = {}

    for i, page in enumerate(doc, start=1):
        tracks, iss, cols = parse_page(page, i, hint)
        score.issues.extend(iss)
        if cols:
            hint = cols
            for c in cols:
                if c.label_source == "label":
                    label_names[c.key] = c.name
                if c.string_count:
                    string_votes.setdefault(c.key, {})
                    string_votes[c.key][c.string_count] = (
                        string_votes[c.key].get(c.string_count, 0) + 1
                    )
        # 本页所有新轨的补位基线：必须是**进入本页之前**的小节数。
        # 用页内的实时最大值会把本页刚建的轨也算进去（第 1 页就会凭空多出 8 小节）。
        lead_base = max((len(x.measures) for x in merged.values()), default=0)
        for t in tracks:
            key = t.column_key or t.name
            if key not in merged:
                # 中途才出现的轨（第三吉他、后加入的打击乐）：前面那些小节它没有
                # 内容，但必须补空小节，否则它在 masterBar 里会整体前移。
                tr = Track(
                    name=label_names.get(key, t.name),
                    tuning=list(t.tuning),
                    column_key=key,
                )
                if lead_base and order:
                    ref = merged[order[0]].measures[:lead_base]
                    tr.measures.extend(_placeholder_measures(ref))
                    score.issues.append(
                        Issue(
                            code="track_late_entry",
                            severity="info",
                            message=(
                                f"{tr.name} 在第 {i} 页才第一次出现，前面 {lead_base} 小节"
                                "按空小节补齐以保持各轨对齐"
                            ),
                        )
                    )
                merged[key] = tr
                order.append(key)
            merged[key].measures.extend(t.measures)

    score.tracks = [merged[k] for k in order]

    # 调弦/弦数以**多数页**为准：某一页把六弦谱表误检成四线时，不能因此把
    # 整轨改成贝斯调弦（音高会错两个八度，而品位看起来还是对的）。
    for key, votes in string_votes.items():
        tr = merged.get(key)
        if tr is None:
            continue
        best = max(votes.items(), key=lambda kv: kv[1])[0]
        if len(votes) > 1:
            score.issues.append(
                Issue(
                    code="track_string_count_conflict",
                    severity="info",
                    message=(
                        f"{tr.name} 在不同页面被检成不同弦数 {sorted(votes)}，"
                        f"按多数（{best} 弦）处理"
                    ),
                )
            )
        if len(tr.tuning) != best:
            tr.tuning = tuning_for(best)
        score.issues.append(
            Issue(
                code="tuning_assumed",
                severity="info",
                message=(
                    f"{tr.name} 为 {best} 弦，按 "
                    f"{TUNING_LABEL.get(best, '默认调弦')} 处理"
                ),
            )
        )

    # 小节号与时间轴按轨重排：多轨下每轨的 measure.index 必须各自从 1 开始，
    # 且同一 masterBar 的 start_tick 要一致。
    for tr in score.tracks:
        tick = 0
        for n, m in enumerate(tr.measures, start=1):
            m.index = n
            m.start_tick = tick
            tick += m.expected_ticks

    # 拍号必须在 repair 之前传递完：repair_whole_bar_rests 要按 time_sig 算
    # 整小节休止的时值，拍号还没填的话 3/4 里的全休止符会被算成 1920。
    score.issues.extend(fill_time_signatures(score))

    from .repair import (
        repair_durations,
        repair_hold_chords,
        repair_rest_gap,
        repair_stemless_tail,
        repair_tie_across,
        repair_tie_arcs,
        repair_whole_bar_rests,
    )

    score.issues.extend(repair_whole_bar_rests(score))
    score.issues.extend(repair_durations(score))
    # 长音和弦要在拍号传播后、stemless_tail 之前延长：它靠椭圆圈这个确定证据，
    # 而 stemless_tail 靠置信度启发式。顺序反了会让 stemless_tail 抢先把
    # hold_chord 音按「末尾低置信度长音」延长，两者语义不同。
    score.issues.extend(repair_hold_chords(score))
    # tie 长音必须先于 repair_stemless_tail：前者靠谱面弧这个确定证据、只处理
    # 「单个音 + 弧」的小节；后者靠置信度启发式、处理「四分 + 全音符」两个音。
    # 顺序反了会让 tie 弧标记的音被 repair_stemless_tail 抢先把时值改掉。
    score.issues.extend(repair_tie_arcs(score))
    # 跨小节 tie 在 tie_arcs 之后：它会往下一小节开头插入新 beat，改 filled，
    # 必须在 repair_stemless_tail 之前完成，否则 stemless_tail 看到的是
    # 「补音前」的缺口、可能误延长。
    score.issues.extend(repair_tie_across(score))
    score.issues.extend(repair_stemless_tail(score))
    # 补休止必须放最后：tie/长音把该延长的音延到 expected 之后，剩下的缺口
    # 才确定是「TAB 谱面省略的休止符」，这时才补。
    score.issues.extend(repair_rest_gap(score))
    score.issues.extend(validate(score))
    doc.close()
    return score
