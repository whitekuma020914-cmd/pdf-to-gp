"""约束修复 —— 把"符号识别对了但谱面不成立"的情况纠正过来。

这是上一轮架构里第 4 层的最小实现。原型只做一条规则，但它证明了机制可行：
TAB-only 谱面里二分音符和全音符都没有符干，单看一个符号无从判断；
但把它放回小节里就唯一了 —— 一小节有两个均匀分布的"无符干"音，
而 4/4 需要 1920 ticks，那就只能是两个二分音符。
"""
from __future__ import annotations

from scoreir.model import PPQ, Issue, Score, TICKS_DUR, Beat, Note, Rest


def repair_whole_bar_rests(score: Score) -> list[Issue]:
    """把「非 4/4 拍号里的全休止符」按整小节休止处理。

    记谱惯例：全休止符（那个挂在线上、占满整行的矩形）在任何拍号下都表示
    **整小节休止**，不只是 4 拍。所以 3/4 里画一个全休止符，它的时值是 1440
    而不是 1920 —— 如果照字面写 1920，小节会多出 480 tick，导出层只能靠
    "溢出"警告收场，而且后面每小节的时间轴都会歪。
    """
    fixes: list[Issue] = []
    for track in score.tracks:
        for m in track.measures:
            if len(m.beats) != 1:
                continue
            b = m.beats[0]
            if b.rest is None or b.rest.ticks != PPQ * 4:
                continue
            if m.expected_ticks == b.rest.ticks:
                continue  # 4/4 正好，不需要改
            b.rest.ticks = m.expected_ticks
            b.ticks = m.expected_ticks
            b.rest.source = "whole_bar"
            fixes.append(
                Issue(
                    code="whole_bar_rest",
                    severity="info",
                    message=(
                        f"第 {m.index} 小节拍号 {m.time_sig[0]}/{m.time_sig[1]}，"
                        f"全休止符按整小节休止计 {m.expected_ticks} ticks（原按 4 拍算 1920）"
                    ),
                    measure=m.index,
                    bbox=b.rest.bbox,
                )
            )
    return fixes


def repair_durations(score: Score) -> list[Issue]:
    fixes: list[Issue] = []
    for track in score.tracks:
        for m in track.measures:
            if not m.beats:
                continue
            # 只处理"整小节都是低置信度时值"的情形
            if any(b.confidence >= 0.5 for b in m.beats):
                continue
            n = len(m.beats)
            if m.expected_ticks % n != 0:
                continue
            cand = m.expected_ticks // n
            if cand not in TICKS_DUR:
                continue
            old = m.filled_ticks
            for b in m.beats:
                b.ticks = cand
                for note in b.notes:
                    note.ticks = cand
                    note.confidence = min(1.0, note.confidence * 2.0)  # 由上下文补齐，可信度回升
                if b.rest is not None:
                    # 休止符的时值必须跟着拍长一起改，否则 IR 自相矛盾
                    b.rest.ticks = cand
                b.confidence = b.confidence * 2.0 if b.confidence else 0.7
                b.confidence = min(b.confidence, 0.75)
            cursor = 0
            for b in m.beats:
                b.start_tick = cursor
                cursor += b.ticks
            fixes.append(
                Issue(
                    code="duration_repaired",
                    severity="info",
                    message=(
                        f"第 {m.index} 小节：{n} 个无符干音原按时值 {old} ticks 估，"
                        f"依拍号补齐为 {n} × {TICKS_DUR[cand]}"
                    ),
                    measure=m.index,
                )
            )
    return fixes


def repair_hold_chords(score: Score) -> list[Issue]:
    """把「被椭圆圈标记的长音和弦」延长到整小节（expected_ticks）。

    抽取层（`_staff_measures` 的 ellipse_chord 分支）认出椭圆圈长音和弦后只打
    `hold_chord` 标记、把时值暂记成四分（480），因为**那一时刻 expected_ticks
    还是默认 4/4 的 1920**，拍号要等 `fill_time_signatures` 传播完才正确。若在
    抽取层就直接按 expected 延长，3/4 小节的「附点二分」长音会被错算成全音符
    1920（实测《帽子戏法》Guitar I m50–52，真值附点二分 1440）。

    这里在拍号传播之后跑，把 hold_chord 音延长到 expected_ticks（整小节长音）。
    hold_chord 分两档：
      - "hold"：有延续弧的确定长音，任何拍号都延长到 expected；
      - "plain"：无延续弧的椭圆圈，只在**短拍号**（expected < 4 拍）下才当
        整小节长音（4/4 下无弧椭圆圈大概率是琶音圈，不能当长音）。
    判据（都要求同时成立）：
      1. beat.hold_chord 非空；
      2. 它是本小节**最后一个**音（长音和弦占满整小节，后面不该还有别的音；
         若后面还有音，说明这不是「整小节长音」而是被误标记，宁可不动）。
    """
    fixes: list[Issue] = []
    for track in score.tracks:
        for m in track.measures:
            if not m.beats:
                continue
            tail = m.beats[-1]
            if not tail.hold_chord:
                continue
            if tail.rest is not None:
                continue
            # 无延续弧的椭圆圈（plain）：只在短拍号下才当整小节长音。
            if tail.hold_chord == "plain" and m.expected_ticks >= PPQ * 4:
                continue
            # 长音和弦占满整小节：它的时值就是 expected_ticks。
            target = m.expected_ticks
            if target <= 0:
                continue
            old = tail.ticks
            if old == target:
                continue
            tail.ticks = target
            for note in tail.notes:
                note.ticks = target
            # 光标重排（后面通常没有别的 beat，但保守起见重排一遍）
            cursor = 0
            for b in m.beats:
                b.start_tick = cursor
                cursor += b.ticks
            fixes.append(
                Issue(
                    code="hold_chord_repaired",
                    severity="info",
                    message=(
                        f"第 {m.index} 小节的椭圆圈长音和弦延长到整小节："
                        f"{old} → {target} ticks"
                    ),
                    measure=m.index,
                )
            )
    return fixes


def repair_stemless_tail(score: Score) -> list[Issue]:
    """把「小节末尾那个无符干的音」当成全音符/长音补足缺口。

    为什么单独一条规则：X 符头吉他谱（如 GP 导出的 `noteheadXOrnate`）里，全音符
    和二分音符**没有空心符头码位**（没有 U+E0A2/E0A3），TAB 上又都不画符干 ——
    于是「四分 + 全音符」的小节会被抽成两个四分，filled=960 对 expected=2400，
    缺 1440 tick（实测《帽子戏法》Guitar I 的 m5/m6/m9/m10 全是这个形）。

    判据（都要求同时成立，缺一不可）：
      1. 小节 filled < expected —— 确实缺拍；
      2. 最后一个 beat 是**低置信度的音**（conf < 0.5，来自 `_infer_ticks` 的
         stemless 分支），不是休止 —— 只有无符干的音才会是这种低置信度；
      3. 缺口不超过全音符（1920 tick）—— 再大就不是"一个音没认对"，而是
         中间真缺了别的音或休止，宁可留着不补、交给出错报告。
    满足就把它延长到 expected，并记 duration_repaired。

    和 repair_durations 的分工：那条处理"整小节都是低置信度音、均匀分拍"，
    这条处理"末尾一个低置信度长音、不均匀"。两条都在 fill_time_signatures
    之后跑，expected_ticks 已经是正确拍号下的值。
    """
    fixes: list[Issue] = []
    for track in score.tracks:
        for m in track.measures:
            if not m.beats or m.filled_ticks >= m.expected_ticks:
                continue
            tail = m.beats[-1]
            # 只认"低置信度的音"：有符干的四分是 0.7+，无符干的 stemless 是 0.33，
            # 0.5 这条线正好把两者分开。休止符（rect/glyph）不算。
            if tail.rest is not None or tail.confidence >= 0.5:
                continue
            # 前面必须至少有一个"高置信度（有符干）"的音，才说明这一小节是
            # "四分 + 全音符"这种混合形态。整小节都是无符干音（全四分）的情形
            # 交给 repair_durations 均匀分拍，不在这里延长最后一个音 —— 否则
            # 会把"三个四分 + 休止"错判成"两四分 + 一个附点二分"。
            if not any(b.rest is None and b.confidence >= 0.5 for b in m.beats[:-1]):
                continue
            gap = m.expected_ticks - m.filled_ticks
            if gap <= 0 or gap > PPQ * 4:  # 全音符 1920 tick 是上限
                continue
            old = tail.ticks
            tail.ticks += gap
            for note in tail.notes:
                note.ticks = tail.ticks
                note.confidence = min(1.0, note.confidence * 2.0)
            tail.confidence = min(0.7, tail.confidence * 2.0)
            cursor = 0
            for b in m.beats:
                b.start_tick = cursor
                cursor += b.ticks
            fixes.append(
                Issue(
                    code="duration_repaired",
                    severity="info",
                    message=(
                        f"第 {m.index} 小节末尾的无符干音按长音处理："
                        f"{old} → {tail.ticks} ticks（补齐 {gap} 缺口）"
                    ),
                    measure=m.index,
                )
            )
    return fixes


def repair_tie_arcs(score: Score) -> list[Issue]:
    """把「被 tie 连音弧标记的音」延长到小节末。

    单音 tie 长音（真值「四分连全音符」）：谱面 TAB 只写**一个**品位数字 +
    一条 tie 弧，表示这个音一直延续到小节末。抽取层（`_staff_measures`）认
    出弧之后只给这个 beat 打 `tied` 标记、不改时值 —— 因为时值要延到
    expected_ticks，而 expected_ticks 必须等 `fill_time_signatures` 把拍号
    传播完才正确（否则 5/4 小节被当成 4/4，只延到 1920，还差 480）。

    判据：beat.tied 为真，且它是本小节**最后一个音**（后面没有别的音或休止）。
    延长到 expected_ticks 填满缺口。若后面还有音，说明是「tie 到下一个音」的
    复杂情形，交给跨小节逻辑（暂不处理），这里不碰。

    和 repair_stemless_tail 的分工：那条处理「四分 + 全音符」两个数字的混合
    形态（靠低置信度 + 前面有高置信度音判据）；这条处理「只有一个数字 + 弧」
    的单音 tie（靠谱面上的弧这个**确定证据**）。两者不重叠。
    """
    fixes: list[Issue] = []
    for track in score.tracks:
        for m in track.measures:
            if not m.beats:
                continue
            # 找到最后一个音（跳过末尾的休止）
            tail = m.beats[-1]
            if tail.rest is not None or not tail.tied:
                continue
            gap = m.expected_ticks - m.filled_ticks
            if gap <= 0:
                continue
            old = tail.ticks
            tail.ticks += gap
            for n in tail.notes:
                n.ticks = tail.ticks
            # tie 弧是谱面上的确定证据，抬置信度
            tail.confidence = min(0.75, tail.confidence * 2.0)
            cursor = 0
            for b in m.beats:
                b.start_tick = cursor
                cursor += b.ticks
            fixes.append(
                Issue(
                    code="tie_arc_held",
                    severity="info",
                    message=(
                        f"第 {m.index} 小节的 tie 长音延长到小节末："
                        f"{old} → {tail.ticks} ticks（补齐 {gap} 缺口）"
                    ),
                    measure=m.index,
                )
            )
    return fixes


def repair_tie_across(score: Score) -> list[Issue]:
    """跨小节 tie：把「下一小节开头同音」标记为 tie destination。

    跨小节 tie（弧右端到达或越过小节线）：真值里是「上一小节末尾音 + 下一小节
    开头同音」两个都写、用 tie 弧连成一个持续音（真 tie）。两个音在谱面上**都
    写了数字**，时值各自完整 —— 所以**不需要补音、也不需要改时值**。

    这里只做一件事：找到上一小节 `tie_across` 末尾音在下一小节开头的同音延续，
    给那个音打 `tie_destination` 标记。导出层据此写 `isTieDestination`，把两个
    音并成一个持续音，消除「多一次起音」（README 第 2 步的目标）。

    判据：下一小节**开头**（start_tick 最小的那个 beat）里，和 tie_across 末尾
    音同弦、同品的音。取下一小节第一个 beat 里的第一个音即可（tie 延续音必然
    是小节里最早的那个起音）。

    （注：这里**不**用「单音同弦同品」做内容兜底 —— 实测该信号在 Bass / Guitar II
    上大量误伤：Bass 根音持续（`1/5`/`2/4` 反复）有 32 处单音同弦同品相邻小节，
    但真值 tie 的位置与之并不一一对应。所以内容兜底不可靠，只能靠弧几何证据。
    无弧的跨页 tie（如 m84→85）属召回边界，见 README「下一步」。）
    """
    fixes: list[Issue] = []
    for track in score.tracks:
        by_index = {m.index: m for m in track.measures}
        for m in track.measures:
            for beat in m.beats:
                if not beat.tie_across or beat.rest is not None or not beat.notes:
                    continue
                nxt = by_index.get(m.index + 1)
                if nxt is None or nxt.placeholder or not nxt.beats:
                    continue
                # 下一小节第一个非休止 beat
                first_beat = next((b for b in nxt.beats if b.rest is None), None)
                if first_beat is None:
                    continue
                # 找同弦同品的音，标记 destination
                src = {(n.string, n.fret) for n in beat.notes}
                hit = False
                for n in first_beat.notes:
                    if (n.string, n.fret) in src:
                        n.tie_destination = True
                        hit = True
                if hit:
                    fixes.append(
                        Issue(
                            code="tie_across",
                            severity="info",
                            message=(
                                f"第 {m.index}→{nxt.index} 小节跨小节 tie："
                                f"第 {nxt.index} 小节开头同音已标记为 tie 接续端"
                            ),
                            measure=nxt.index,
                        )
                    )
    return fixes


def repair_rest_gap(score: Score) -> list[Issue]:
    """把「小节末尾到拍号边界之间没写音符」的缺口补成休止符。

    为什么需要它：TAB 谱面**不画休止符**（真值 .gp 里音符之间的空拍是 GP 标准
    记谱的休止符，在 TAB 视图里被省略了）。于是「四分和弦 + 三个休止」的小节，
    抽取层只能看到那个和弦，filled 停在 480、expected 是 2400 —— 缺的 1920 在
    谱面上根本不存在、无从「识别」，只能靠「音符没写的位置就是休止」这条记谱
    惯例推出来。

    这条规则必须排在 repair_tie_arcs / repair_tie_across / repair_stemless_tail
    之后：那几个先处理「该被 tie 或长音延长」的音，等它们把该延长的都延到
    expected 之后，剩下的缺口才**确定是休止**。若末尾音还带着 tied/tie_across
    标记却仍然缺拍，说明 tie 延长没成功，宁可留着不补、交给 R1 报错，也别把
    一个该延续的音误补成休止。
    """
    fixes: list[Issue] = []
    for track in score.tracks:
        for m in track.measures:
            gap = m.expected_ticks - m.filled_ticks
            if gap <= 0:
                continue
            # 末尾有音且带 tied 标记 = 该延长到小节末而非补休止，跳过（应由
            # repair_tie_arcs 兜底）。注意：tie_across（跨小节 tie）**不**跳过 ——
            # 它只表示「这个音连到下一小节」，音本身的时值不变，这个音之后仍可能
            # 有一个休止符（真值 m17 末尾就是「tie 到 m18 的音 + 一个八分休止」）。
            if m.beats:
                tail = m.beats[-1]
                if tail.rest is None and tail.tied:
                    continue
            start = m.filled_ticks
            m.beats.append(
                Beat(
                    start_tick=start,
                    ticks=gap,
                    rest=Rest(ticks=gap, source="inferred", confidence=0.25),
                    confidence=0.25,
                )
            )
            fixes.append(
                Issue(
                    code="rest_gap_filled",
                    severity="info",
                    message=(
                        f"第 {m.index} 小节末尾补 {gap} ticks 休止符（推断，"
                        "TAB 谱面不画休止符）"
                    ),
                    measure=m.index,
                )
            )
    return fixes
