#!/usr/bin/env node
/**
 * ScoreIR JSON  ->  Guitar Pro 7+ (.gp)
 *
 * 这个文件是「架构第 6 层」的最小实现：不自己写二进制 writer，把 IR 翻译成
 * alphaTab 的 Score 对象，交给 `Gp7Exporter` 序列化。
 *
 * 三条硬规则（都是踩过才写下来的）：
 *
 * 1. 小节的拍必须刚好填满拍号。IR 里没有休止符模型，所以缺口在这里补空拍，
 *    并写进报告的 `synthesizedRests` —— 不许静默补齐，否则用户永远不知道
 *    他看到的谱里有一部分是猜的。
 * 2. 时值换算不了就报错，不许四舍五入。一个 200 tick 的拍被改成 240，
 *    后面整小节的口型全歪，而且不会抛异常。
 * 3. h/p/slide 是「和上一个音的关系」，不是单个音的属性。IR 按记法约定把
 *    标记挂在目标音上（5h7 挂在 7），alphaTab 却要挂在源音上 —— 必须转一道。
 *
 * 用法：
 *   node src/exporter/ir2gp.mjs out/fixture_tab.ir.json
 *   node src/exporter/ir2gp.mjs in.ir.json -o out/song.gp --report out/export.json
 */
import fs from 'node:fs';
import path from 'node:path';
import * as alphaTab from '@coderline/alphatab';

const { model } = alphaTab;

// --------------------------------------------------------------------------- //
// 时值：tick <-> (Duration, dots)
// --------------------------------------------------------------------------- //
const BASE_DURATIONS = () => [
  [model.Duration.Whole, 4],
  [model.Duration.Half, 2],
  [model.Duration.Quarter, 1],
  [model.Duration.Eighth, 0.5],
  [model.Duration.Sixteenth, 0.25],
  [model.Duration.ThirtySecond, 0.125],
];

const DOT_MULT = [1, 1.5, 1.75];

function durationName(d) {
  for (const k of Object.keys(model.Duration)) {
    if (model.Duration[k] === d) return k;
  }
  return String(d);
}

/** tick -> {duration, dots}；返回 null 表示这个时值在 GP 的记谱体系里表达不出来。 */
function resolveDuration(ticks, ppq) {
  for (const [dur, beats] of BASE_DURATIONS()) {
    for (let dots = 0; dots < DOT_MULT.length; dots++) {
      const v = ppq * beats * DOT_MULT[dots];
      if (Math.abs(v - ticks) < 0.5) return { duration: dur, dots };
    }
  }
  return null;
}

/**
 * 位置感知的休止拆分。
 *
 * 光看总长够不够是错的：4/4 里从第 2 拍开始休 3 拍，写成「附点二分休止」总长也对
 * （1440),可它跨越了小节中点，排版时休止符会画在一个"什么都不是"的位置上 ——
 * 肉眼看就是"休止符位置不对"。规范写法是「四分 + 二分」。
 *
 * 规则：
 *   1. 只用无附点的二进制时值（全/二分/四分/八分/十六分/三十二分）；
 *   2. 时值 t 必须能被起拍位置整除（atTick % t === 0），否则这个休止符会
 *      跨到拍点/中点之外，视觉上就跑位了。
 */
function decomposeRests(ticks, atTick, ppq) {
  const steps = [
    [model.Duration.Whole, 4 * ppq],
    [model.Duration.Half, 2 * ppq],
    [model.Duration.Quarter, ppq],
    [model.Duration.Eighth, ppq / 2],
    [model.Duration.Sixteenth, ppq / 4],
    [model.Duration.ThirtySecond, ppq / 8],
  ];
  const out = [];
  let left = ticks;
  let at = atTick;
  while (left > 0.5) {
    const hit = steps.find(([, t]) => t <= left + 0.5 && Math.abs(at % t) < 0.5);
    if (!hit) break;
    out.push({ duration: hit[0], dots: 0, ticks: hit[1] });
    left -= hit[1];
    at += hit[1];
  }
  return { rest: out, leftover: left };
}

/** 把一段 tick 拆成若干个可记谱的拍（贪心：先大后小）。每项都带实际 tick 数。 */
function decompose(ticks, ppq) {
  const out = [];
  let left = ticks;
  const cands = [];
  for (const [dur, beats] of BASE_DURATIONS()) {
    for (let dots = 0; dots < DOT_MULT.length; dots++) {
      cands.push({ duration: dur, dots, ticks: ppq * beats * DOT_MULT[dots] });
    }
  }
  cands.sort((a, b) => b.ticks - a.ticks);
  while (left > 0.5) {
    const hit = cands.find((c) => c.ticks <= left + 0.5);
    if (!hit) break; // 剩下不足 32 分音符，放弃
    out.push({ duration: hit.duration, dots: hit.dots, ticks: hit.ticks });
    left -= hit.ticks;
  }
  return { rest: out, leftover: left };
}

// --------------------------------------------------------------------------- //
// 技巧：IR 记法约定 -> alphaTab 字段
// --------------------------------------------------------------------------- //
const TECH_ALIAS = {
  hammer_on: 'hammer',
  hammer: 'hammer',
  pull_off: 'pull',
  pull: 'pull',
  slide_up: 'slide_up',
  slide_down: 'slide_down',
  '/': 'slide_up',
  '\\': 'slide_down',
  vibrato: 'vibrato',
  '~': 'vibrato',
  palm_mute: 'palm_mute',
  let_ring: 'let_ring',
  harmonic: 'harmonic',
  dead: 'dead',
};

function normalizeTech(tech) {
  return (tech || []).map((t) => TECH_ALIAS[String(t).toLowerCase()] ?? String(t).toLowerCase());
}

// --------------------------------------------------------------------------- //
// 主构建
// --------------------------------------------------------------------------- //
function buildScore(ir, report) {
  const ppq = ir.ppq || 480;
  const tracks = ir.tracks || [];
  if (tracks.length === 0) throw new Error('IR 里没有 tracks');

  const measureCounts = tracks.map((t) => t.measures.length);
  const barCount = Math.max(...measureCounts);
  if (new Set(measureCounts).size > 1) {
    report.warnings.push(`各轨小节数不一致 ${measureCounts}，按最大值 ${barCount} 建 masterBar`);
  }

  const score = new model.Score();
  score.title = ir.title || '';
  score.subTitle = '';
  score.artist = '';

  // --- masterBar：拍号是全局的，取第一轨 ---
  const firstMeasures = tracks[0].measures;
  for (let i = 0; i < barCount; i++) {
    const mb = new model.MasterBar();
    const sig = firstMeasures[i]?.timeSignature || [4, 4];
    mb.timeSignatureNumerator = sig[0];
    mb.timeSignatureDenominator = sig[1];
    score.addMasterBar(mb);
  }

  // GPIF 的 <Notes> 是全局扁平表，id 必须整份谱唯一。
  // 这里如果按轨重置计数器，第二轨的 note id 会覆盖第一轨，
  // 表现是"节奏轨突然弹出主音轨的音"，而且不报任何错。
  let noteSeq = 0;

  // --- 每轨 ---
  for (const [ti, irTrack] of tracks.entries()) {
    const track = new model.Track();
    track.name = irTrack.name || `Guitar ${ti + 1}`;
    track.shortName = track.name;
    track.playbackInfo.program = 25; // GM 25 = 原声吉他；只影响音色，不影响记谱
    track.playbackInfo.volume = 15;
    track.playbackInfo.balance = 8;
    track.ensureStaveCount(1);
    score.addTrack(track);

    const staff = track.staves[0];
    staff.showTablature = true;
    staff.showStandardNotation = false; // 源稿是纯六线谱，就不要凭空生成五线谱
    staff.capo = irTrack.capo || 0;
    const tuningValues = [...(irTrack.tuning || [64, 59, 55, 50, 45, 40])];
    // tunings 数组两种约定的方向恰好一致（index 0 = 最高音弦），所以调弦不用翻；
    // 需要翻转的只是 note.string（见 addNotes 里的说明）。
    const stringCount = tuningValues.length;
    // 谱表线数必须跟着调弦走。不写这一句会沿用 alphaTab 的默认值 5（五线谱的线数），
    // 写进 GPIF 就是 <LineCount>5</LineCount>：六弦谱被渲染成 5 行 TAB，
    // 第 6 弦的音直接掉到谱表外面，休止符也跟着整体错位。
    staff.standardNotationLineCount = stringCount;
    // 先试已知调弦预设（这样 GP 里显示 "Guitar Standard Tuning" 而不是自造名），
    // 认不出来才退化成自定义调弦
    const preset = model.Tuning.findTuning?.(tuningValues);
    const tuning = preset ?? new model.Tuning();
    tuning.tunings = tuningValues;
    if (!preset) tuning.name = `Custom ${tuningValues.length}-string`;
    staff.stringTuning = tuning;

    // 跨小节追踪「同弦上一个音」，因为 h/p/slide 可以跨小节线
    const lastByString = new Map();

    for (let mi = 0; mi < barCount; mi++) {
      const irMeasure = irTrack.measures[mi];
      const bar = new model.Bar();
      staff.addBar(bar);
      const voice = new model.Voice();
      bar.addVoice(voice);

      const expected = irMeasure
        ? (irMeasure.timeSignature
            ? irMeasure.timeSignature[0] * (4 * ppq / irMeasure.timeSignature[1])
            : irMeasure.expectedTicks)
        : 4 * ppq;

      if (!irMeasure) {
        // 该轨这一小节缺失，补全休止
        const emitted = emitRests(voice, expected, ppq, report, mi, 'missing_measure', 0);
        report.restOnlyBars.push({ measure: mi + 1, ticks: Math.round(emitted), reason: 'missing_measure' });
        continue;
      }

      const beats = [...irMeasure.beats].sort((a, b) => a.startTick - b.startTick);
      // cursor 记的是「GP 里已经写到哪了」，不是 IR 的声明位置。
      // 两者必须分开：一旦某拍时值降级，GP 会落后于 IR，用 IR 的位置算补休止
      // 会让整小节短一截（这个坑直接把 bar 长度写成 1860 而不是 1920）。
      let cursor = 0;
      let noteCount = 0;
      const restMark = report.detectedRests.length;

      for (const irBeat of beats) {
        // (a) 补到 IR 声明的起拍位置，不让时值偷偷流失
        if (irBeat.startTick > cursor + 0.5) {
          cursor += emitRests(voice, irBeat.startTick - cursor, ppq, report, mi, 'gap_fill', cursor);
        }

        // (b) 起拍位置对不上，说明上游时值算错了，这里必须留痕
        if (Math.abs(irBeat.startTick - cursor) > 0.5) {
          report.startTickDrift.push({
            measure: mi + 1,
            irStartTick: irBeat.startTick,
            emittedStartTick: cursor,
            delta: cursor - irBeat.startTick,
          });
        }

        // (b2) 拍的时值取「拍声明」和「音符实际」里较小的那个。
        // IR 里 Beat.ticks 与 Note.ticks 可能互相矛盾（上游按符杠/间距估的拍长，
        // 和音符本身对不上），两个方向都会出事：
        //   beat 960 / note 480 → 按 beat 写，四分音符被拉成二分，这个小节
        //     后面的休止符整体后移一拍，表现是"休止符位置不对"；
        //   beat 240 / note 480 → 按 note 写，八分音符变成四分，横跨两拍。
        // 取小值两边都不会越界，差额交给 gap_fill / tail_fill 补。
        let beatTicks = irBeat.ticks;
        if (irBeat.rest) {
          // IR 说这里谱面上画了休止符：用它的时值，别让 beat 声明把休止符拉长/压短
          const restTicks = irBeat.rest.ticks || irBeat.ticks;
          if (Math.abs(restTicks - irBeat.ticks) > 0.5) {
            report.warnings.push(
              `第 ${mi + 1} 小节 @tick ${irBeat.startTick} 的休止符声明 ${restTicks} tick，` +
                `拍长 ${irBeat.ticks} tick，按休止符写`
            );
          }
          beatTicks = restTicks;
        } else if (irBeat.notes && irBeat.notes.length) {
          const noteTicks = Math.max(...irBeat.notes.map((n) => n.ticks || irBeat.ticks));
          if (Math.abs(noteTicks - irBeat.ticks) > 0.5) {
            const shorter = noteTicks < irBeat.ticks;
            report.durationAdjustments.push({
              measure: mi + 1,
              startTick: irBeat.startTick,
              irTicks: irBeat.ticks,
              emittedTicks: Math.min(noteTicks, irBeat.ticks),
              reason: shorter ? 'note_shorter_than_beat' : 'note_longer_than_beat',
            });
            beatTicks = Math.min(noteTicks, irBeat.ticks);
          }
        }

        // 三连音：IR 带 tuplet 标记时，`beatTicks` 存的是**实际**时值（如八分三连音
        // = 160 tick），这个值 resolve 不出来。要先换算回「名义时值」（160 × 3/2 =
        // 240 = 八分）去 resolve，再把 tuplet 写到 beat 上，GP 才能同时记对时间轴
        // 和谱面标记。无 tuplet 标记时的 160 tick 走下面 not_representable 降级。
        const tuplet = irBeat.tuplet && irBeat.tuplet.length === 2 ? irBeat.tuplet : null;
        const res = tuplet
          ? resolveDuration((beatTicks * tuplet[0]) / tuplet[1], ppq)
          : resolveDuration(beatTicks, ppq);
        if (!res) {
          // 这个时值在 GP 的记谱体系里表达不出来（例如三连音没带 tuplet 信息）。
          // 退化为「不大于原值的最大可记谱时值」，差额立刻补休止 ——
          // 否则 GP 的时间轴会短一截，后面所有音的位置全歪。
          const near = decompose(beatTicks, ppq).rest[0];
          report.durationAdjustments.push({
            measure: mi + 1,
            startTick: irBeat.startTick,
            irTicks: beatTicks,
            emittedTicks: near ? near.ticks : 0,
            reason: 'not_representable',
          });
          if (near) {
            const beat = new model.Beat();
            beat.duration = near.duration;
            beat.dots = near.dots;
            beat.dynamics = model.DynamicValue.MF;
            noteCount += addNotes(beat, irBeat, mi, lastByString, report, () => noteSeq++, stringCount);
            voice.addBeat(beat);
            cursor += near.ticks;
            if (irBeat.rest) recordRest(report, irBeat, mi, near.ticks);
            const remainder = beatTicks - near.ticks;
            if (remainder > 0.5) {
              cursor += emitRests(voice, remainder, ppq, report, mi, 'duration_remainder', cursor);
            }
          }
          continue;
        }

        const beat = new model.Beat();
        beat.duration = res.duration;
        beat.dots = res.dots;
        if (tuplet) {
          beat.tupletNumerator = tuplet[0];
          beat.tupletDenominator = tuplet[1];
        }
        // 不显式写就会被写成 F，谱面上第一个音底下多出一个 f，像是识别出来的力度
        beat.dynamics = model.DynamicValue.MF;
        noteCount += addNotes(beat, irBeat, mi, lastByString, report, () => noteSeq++, stringCount);
        voice.addBeat(beat);
        cursor += beatTicks;
        if (irBeat.rest) recordRest(report, irBeat, mi, beatTicks);
      }

      // (c) 收尾补满
      if (cursor < expected - 0.5) {
        cursor += emitRests(voice, expected - cursor, ppq, report, mi, 'tail_fill', cursor);
      } else if (cursor > expected + 0.5) {
        report.warnings.push(
          `第 ${mi + 1} 小节溢出 ${cursor - expected} tick（内容超出拍号），GP 里会显示为不完整小节`
        );
      }

      // (d) 一个音都没有的小节。分两种，性质完全不同：
      //     整小节休止**本身合法**，而且是原谱上真画出来的（全休止符）；
      //     但如果是我们补出来的，用户必须知道这不是识别结果。
      if (noteCount === 0) {
        report.restOnlyBars.push({
          measure: mi + 1,
          ticks: Math.round(cursor),
          restDetected: report.detectedRests.length > restMark,
        });
      }
    }
  }

  score.finish(new alphaTab.Settings());
  return score;
}

/** 记录"这个休止符是从谱面上认出来的"，与 synthesizedRests（补出来的）分开算。 */
function recordRest(report, irBeat, measureIdx, ticks) {
  report.detectedRests.push({
    measure: measureIdx + 1,
    startTick: irBeat.startTick,
    ticks,
    source: irBeat.rest.source,
    confidence: irBeat.rest.confidence,
  });
}

/** 往声部里补 `ticks` 长度的休止，并把「这里补了多少」记进报告。 */
function emitRests(voice, ticks, ppq, report, measureIdx, reason, atTick) {
  if (ticks <= 0.5) return 0;
  // 位置对齐用 atTick：同一段 1440，从第 1 拍起和从第 2 拍起要拆成不同的写法
  const { rest, leftover } = decomposeRests(ticks, atTick, ppq);
  for (const r of rest) {
    const b = new model.Beat();
    b.duration = r.duration;
    b.dots = r.dots;
    b.dynamics = model.DynamicValue.MF;
    // 绝对不能写 b.isEmpty = true。
    // alphaTab 的 GPIF 写出器判定「这个声部是空的」的依据不是「有没有音」，
    // 而是「这一小节所有拍都标了 isEmpty」—— 命中就把整小节写成
    // <Voices>-1 -1 -1 -1</Voices>，声部整个不进文件。
    // 后果：回读时整小节只补一个四分休止，1920 tick 塌成 480，而且不报任何错。
    // 留 isEmpty=false 且不挂 note，渲染出来同样是休止符，但会被完整写入。
    b.isEmpty = false;
    voice.addBeat(b);
  }
  const emitted = rest.reduce((a, r) => a + r.ticks, 0);
  if (emitted > 0.5) {
    report.synthesizedRests.push({ measure: measureIdx + 1, atTick, ticks: emitted, reason });
  }
  if (leftover > 0.5) {
    report.warnings.push(
      `第 ${measureIdx + 1} 小节有 ${leftover} tick 无法记谱` +
        `（约 ${(leftover / ppq).toFixed(3)} 拍，最小记谱单位是 32 分音符）`
    );
  }
  return emitted;
}

function addNotes(beat, irBeat, measureIdx, lastByString, report, nextId, stringCount) {
  const notes = [...(irBeat.notes || [])];
  for (const irNote of notes) {
    const note = new model.Note();
    note.id = nextId();
    // 弦号必须翻转。两边的 1 指的是相反的弦：
    //   IR     string 1 = 最高音弦（TAB 最上面一条线，与 Guitar Pro 界面一致）
    //   alphaTab string 1 = 最低音弦（音高按 tunings[末尾] 算，见 Note.string 文档
    //                        "1 is the lowest string ... and the bottom line"）
    // 不翻转的话每个音都落到镜像的弦上：E4+5=69 会被写成 E2+5=45，差两个八度。
    // 最阴的地方是回读校验如果也按同一套约定读，往返完全自洽，测试一路通过。
    const gpString = stringCount + 1 - irNote.string;
    note.string = gpString;
    const dead = irNote.fret === null || irNote.fret === undefined;
    note.fret = dead ? 0 : irNote.fret;
    if (dead) note.isDead = true;

    // 跨小节 tie 的接续端：IR 里标了 tieDestination，导出成 alphaTab 的
    // isTieDestination，让 GP 把「上一小节末尾同音 + 这个音」并成一个持续音，
    // 消除「多一次起音」。
    if (irNote.tieDestination === true) {
      note.isTieDestination = true;
    }

    const techs = normalizeTech(irNote.tech);
    if (techs.includes('dead')) note.isDead = true;

    for (const t of techs) {
      switch (t) {
        case 'vibrato':
          note.vibrato = model.VibratoType.Slight;
          break;
        case 'palm_mute':
          beat.isPalmMute = true;
          note.isPalmMute = true;
          break;
        case 'let_ring':
          beat.isLetRing = true;
          note.isLetRing = true;
          break;
        case 'harmonic':
          note.harmonicType = model.HarmonicType.Natural;
          break;
        case 'hammer':
        case 'pull':
        case 'slide_up':
        case 'slide_down': {
          // 语义在「上一个音」身上，不是这个音
          const prev = lastByString.get(gpString);
          if (!prev) {
            report.unsupported.push({
              code: `orphan_${t}`,
              detail: `第 ${measureIdx + 1} 小节 ${irNote.string} 弦的 ${t} 找不到源音，已丢弃`,
            });
            break;
          }
          if (t === 'hammer' || t === 'pull') {
            prev.isHammerPullOrigin = true;
          } else if (t === 'slide_up') {
            prev.slideOutType = model.SlideOutType.Shift;
            note.slideInType = model.SlideInType.IntoFromBelow;
          } else {
            prev.slideOutType = model.SlideOutType.Shift;
            note.slideInType = model.SlideInType.IntoFromAbove;
          }
          break;
        }
        default:
          report.unsupported.push({
            code: `unknown_tech:${t}`,
            detail: `第 ${measureIdx + 1} 小节 ${irNote.string} 弦技巧 ${t} 暂不支持`,
          });
      }
    }

    beat.addNote(note);
    lastByString.set(gpString, note);
  }
  return notes.length;
}

// --------------------------------------------------------------------------- //
// CLI
// --------------------------------------------------------------------------- //
function main() {
  const argv = process.argv.slice(2);
  if (argv.length === 0 || argv[0] === '-h' || argv[0] === '--help') {
    console.log('用法: node src/exporter/ir2gp.mjs <ir.json> [-o out.gp] [--report r.json] [--alphatex t.txt]');
    process.exit(argv.length === 0 ? 1 : 0);
  }

  const irPath = argv[0];
  const getFlag = (name, def) => {
    const i = argv.indexOf(name);
    return i >= 0 && argv[i + 1] ? argv[i + 1] : def;
  };
  const outPath = getFlag('-o', irPath.replace(/\.ir\.json$/i, '').replace(/\.json$/i, '') + '.gp');
  const reportPath = getFlag('--report', outPath.replace(/\.gp$/i, '.export.json'));
  const texPath = getFlag('--alphatex', null);

  const ir = JSON.parse(fs.readFileSync(irPath, 'utf8'));
  const report = {
    input: path.resolve(irPath),
    output: path.resolve(outPath),
    ppq: ir.ppq || 480,
    tracks: 0,
    measures: 0,
    beats: 0,
    notes: 0,
    synthesizedRests: [],
    detectedRests: [],
    restOnlyBars: [],
    startTickDrift: [],
    durationAdjustments: [],
    unsupported: [],
    warnings: [],
  };

  const score = buildScore(ir, report);

  report.tracks = score.tracks.length;
  report.measures = score.masterBars.length;
  report.beats = score.tracks.reduce(
    (a, t) => a + t.staves[0].bars.reduce((x, b) => x + b.voices[0].beats.length, 0),
    0
  );
  report.notes = score.tracks.reduce(
    (a, t) => a + t.staves[0].bars.reduce((x, b) => x + b.voices[0].beats.reduce((y, bt) => y + bt.notes.length, 0), 0),
    0
  );

  report.trackNamesBeforeExport = score.tracks.map((t) => t.name);

  const settings = new alphaTab.Settings();
  const bytes = new alphaTab.exporter.Gp7Exporter().export(score, settings);
  report.trackNamesAfterExport = score.tracks.map((t) => t.name);
  fs.mkdirSync(path.dirname(path.resolve(outPath)), { recursive: true });
  fs.writeFileSync(outPath, bytes);

  report.bytes = bytes.length;
  // 校验：必须是 ZIP 容器（GPIF 就是 zip 包着 BXML）
  report.magic = Array.from(bytes.slice(0, 4)).join(',');
  report.isZipContainer = bytes[0] === 0x50 && bytes[1] === 0x4b;

  if (texPath) {
    const tex = new alphaTab.exporter.AlphaTexExporter().export(score, settings);
    fs.writeFileSync(texPath, new TextDecoder().decode(tex), 'utf8');
    report.alphatex = path.resolve(texPath);
  }

  fs.writeFileSync(reportPath, JSON.stringify(report, null, 2), 'utf8');

  console.log(`GP  : ${outPath}  (${bytes.length} 字节, ZIP=${report.isZipContainer})`);
  console.log(
    `轨/小节/拍/音: ${report.tracks} / ${report.measures} / ${report.beats} / ${report.notes}` +
      `   识别休止=${report.detectedRests.length}  补休止=${report.synthesizedRests.length}` +
      `  起拍偏移=${report.startTickDrift.length}` +
      `  时值降级=${report.durationAdjustments.length}  不支持技巧=${report.unsupported.length}`
  );
  if (report.restOnlyBars.length) {
    // 分两拨报：识别的整小节休止是**结论**，补出来的才是**待核对项**
    const detected = report.restOnlyBars.filter((b) => b.restDetected);
    const guessed = report.restOnlyBars.filter((b) => !b.restDetected);
    if (detected.length) {
      const bars = detected.map((b) => `m${b.measure}`).join(', ');
      console.log(`整小节休止: ${bars}（休止符是从原谱识别出来的）`);
    }
    if (guessed.length) {
      const bars = guessed.map((b) => `m${b.measure}`).join(', ');
      console.log(`无音小节: ${bars}（整小节没抽到音，休止是补的，不是识别所得）`);
    }
  }
  for (const w of report.warnings) console.log(`WARN ${w}`);
  for (const u of report.unsupported.slice(0, 8)) console.log(`SKIP ${u.detail}`);
  console.log(`报告: ${reportPath}`);
}

main();
