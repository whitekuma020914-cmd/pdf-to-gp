#!/usr/bin/env node
/**
 * .gp  ->  逐音符对照 IR 的回归校验
 *
 * 这里刻意不复用 ir2gp 的任何逻辑：走 alphaTab 自己的 Gp7Importer 把文件重新
 * 读回来，再从零算一遍小节内位置，和 IR 对账。如果两边是同一份代码，这个测试
 * 就没有意义了。
 *
 * 校验项：音（弦+品）、死音、h/p、滑音、揉弦、每小节总时值、以及有无多余音。
 *
 * 用法：node src/exporter/gpverify.mjs out/fixture_tab.ir.json out/fixture_tab.gp
 * 退出码：0 全对；1 有差异。
 */
import fs from 'node:fs';
import * as alphaTab from '@coderline/alphatab';

const { model } = alphaTab;
const DOT_MULT = [1, 1.5, 1.75];

function durTicks(duration, dots, ppq) {
  return (ppq * 4) / duration * (DOT_MULT[dots] ?? 1);
}

function techOfAlpha(note) {
  const t = new Set();
  if (note.isDead) t.add('dead');
  if (note.isHammerPullOrigin) t.add('hp_origin');
  if (note.vibrato !== model.VibratoType.None) t.add('vibrato');
  if (note.slideOutType === model.SlideOutType.Shift) t.add('slide_out');
  if (note.slideInType === model.SlideInType.IntoFromBelow) t.add('slide_in_below');
  if (note.slideInType === model.SlideInType.IntoFromAbove) t.add('slide_in_above');
  return t;
}

/**
 * 从 IR 侧提取「应该长什么样」。h/p/slide 的语义在源音上，这里先做同样的转换，
 * 再和 GP 对账。
 *
 * 键里带**轨号**：多轨谱每轨的小节号都从 1 开始，不带轨号第二轨的音会覆盖第一轨
 * 的同位置音 —— 两边都是"命中"，整轨错位却查不出来（跟 note id 那个坑同源）。
 */
function expectedFromIR(ir, ti) {
  const ppq = ir.ppq || 480;
  const byKey = new Map();
  const track = ir.tracks[ti];
  const lastByString = new Map();
  let totalTicks = 0;

  track.measures.forEach((m, mi) => {
    for (const b of [...m.beats].sort((x, y) => x.startTick - y.startTick)) {
      totalTicks++;
      for (const n of b.notes) {
        const key = `${ti}|${mi}|${n.string}|${Math.round(b.startTick)}`;
        const tech = new Set();
        if (n.fret === null || n.fret === undefined) tech.add('dead');
        for (const raw of n.tech || []) {
          const t = String(raw).toLowerCase();
          if (t === 'vibrato' || t === '~') tech.add('vibrato');
          if (['hammer_on', 'hammer', 'pull_off', 'pull', 'slide_up', 'slide_down', '/', '\\'].includes(t)) {
            const prev = lastByString.get(`${mi}|${n.string}`) || lastByString.get(`${n.string}`);
            if (prev) {
              if (t === 'slide_up') { prev.tech.add('slide_out'); tech.add('slide_in_below'); }
              else if (t === 'slide_down') { prev.tech.add('slide_out'); tech.add('slide_in_above'); }
              else prev.tech.add('hp_origin');
            }
          }
        }
        const rec = {
          track: ti,
          measure: mi,
          string: n.string,
          startTick: Math.round(b.startTick),
          fret: n.fret ?? 0,
          midi: typeof n.midi === 'number' ? n.midi : null,
          // 死音的 midi 现在也会被填成空弦音高（midi_on 对 fret=null 返回 tuning），
          // 和 GP 侧 isDead 的真死音口径要一致，否则逐对比对数量会差 1。
          isDead: n.fret === null,
          tech,
        };
        byKey.set(key, rec);
        lastByString.set(`${mi}|${n.string}`, rec);
        lastByString.set(`${n.string}`, rec);
      }
    }
  });
  return { byKey, ppq, beatCount: totalTicks };
}

/** 从 .gp 重新读回来的实际内容（**全部轨**）。 */
function actualFromGp(gpPath, ppq) {
  const bytes = new Uint8Array(fs.readFileSync(gpPath));
  const score = alphaTab.importer.ScoreLoader.loadScoreFromBytes(bytes, new alphaTab.Settings());
  const byKey = new Map();
  const barTicks = [];   // barTicks[ti] = 该轨每小节实际写进去的 tick
  const trackInfo = [];

  score.tracks.forEach((track, ti) => {
  const staff = track.staves[0];
  trackInfo.push({
    name: track.name,
    bars: staff.bars.length,
    tuning: staff.stringTuning.tunings,
    showTablature: staff.showTablature,
    showStandardNotation: staff.showStandardNotation,
  });
  const ticksOfTrack = [];
  // 这个校验器必须独立于导出器，包括弦号约定。
  // alphaTab 的 string 1 = 最低音弦，IR 的 string 1 = 最高音弦，
  // 所以这里要再翻一次才能和 IR 对上 —— 如果导出器漏了翻转，
  // 两边都镜像，键名仍然一致，测试会静默通过（这是它之前没抓到 bug 的原因）。
  const stringCount = staff.stringTuning.tunings.length;

  staff.bars.forEach((bar, mi) => {
    const voice = bar.voices[0];
    let cursor = 0;
    for (const beat of voice.beats) {
      let t = durTicks(beat.duration, beat.dots, ppq);
      if (beat.tupletNumerator > 1) t = (t * beat.tupletDenominator) / beat.tupletNumerator;
      for (const n of beat.notes) {
        const irString = stringCount + 1 - n.string;
        byKey.set(`${ti}|${mi}|${irString}|${Math.round(cursor)}`, {
          track: ti,
          measure: mi,
          string: irString,
          startTick: Math.round(cursor),
          fret: n.fret,
          midi: typeof n.realValue === 'number' ? n.realValue : null,
          // 死音的 IR midi 是 null，GP 侧却有具体数值，两边都要排除才能逐对比对
          isDead: !!n.isDead,
          tech: techOfAlpha(n),
        });
      }
      cursor += t;
    }
    ticksOfTrack.push(cursor);
  });
  barTicks.push(ticksOfTrack);
  });

  return { score, byKey, barTicks, trackInfo };
}

function main() {
  const [irPath, gpPath] = process.argv.slice(2);
  if (!irPath || !gpPath) {
    console.error('用法: node src/exporter/gpverify.mjs <ir.json> <file.gp>');
    process.exit(2);
  }

  const ir = JSON.parse(fs.readFileSync(irPath, 'utf8'));
  const ppq = ir.ppq || 480;
  const act = actualFromGp(gpPath, ppq);

  // 逐轨汇总：键里已经带轨号，这里只是把各轨的期望合并成一张表。
  const exp = new Map();
  const expBars = [];
  ir.tracks.forEach((t, ti) => {
    const one = expectedFromIR(ir, ti);
    for (const [k, v] of one.byKey) exp.set(k, v);
    // 小节时值的期望用 IR 的「实际内容」（filledTicks：音符 + 休止的时值总和），
    // 而不是拍号声明。真实谱里存在「内容超拍号」的小节（帽子戏法 5/4 段 m17–31
    // 实际是 6 拍、GP 转制时拍号统一简化成 5/4），用拍号声明算期望会把「精确复现
    // 了真值」的小节误报成 barMismatch。回读校验的本意是「IR 和 .gp 是否一致」，
    // 不是「是否符合拍号」，所以期望应取 IR 自己装进去的内容。
    expBars.push(t.measures.map((m) => m.filledTicks ?? m.expectedTicks));
  });

  const missing = [];
  const extra = [];
  const fretDiff = [];
  const techDiff = [];
  const pitchDiff = [];

  for (const [k, e] of exp) {
    const a = act.byKey.get(k);
    if (!a) { missing.push(e); continue; }
    if (a.fret !== e.fret) fretDiff.push({ ...e, actualFret: a.fret });
    const tMissing = [...e.tech].filter((t) => !a.tech.has(t));
    const tExtra = [...a.tech].filter((t) => !e.tech.has(t));
    if (tMissing.length || tExtra.length) techDiff.push({ ...e, missing: tMissing, extra: tExtra });
  }
  for (const [k, a] of act.byKey) if (!exp.has(k)) extra.push(a);

  // 音高是唯一不能用「两边约定一致」蒙过去的维度。
  // 这里刻意不按 string 配对：弦号整体镜像时键会全部不匹配（全进 missing），
  // 拿不到任何能比的键。改成按「轨 + 小节 + 起始 tick + 品位」排序后逐个比绝对音高，
  // 那么弦号、调弦、capo 任何一处错，都会在这里以 12 的倍数暴露出来。
  const posCmp = (x, y) =>
    x.track - y.track || x.measure - y.measure || x.startTick - y.startTick || x.fret - y.fret;
  const expPitch = [...exp.values()]
    .filter((x) => typeof x.midi === 'number' && !x.isDead)
    .sort(posCmp);
  const actPitch = [...act.byKey.values()]
    .filter((x) => typeof x.midi === 'number' && !x.isDead)
    .sort(posCmp);
  if (expPitch.length === 0) {
    // IR 没带 midi（手写用例常见），无从比对，跳过而不是报错
  } else if (expPitch.length === actPitch.length) {
    for (let i = 0; i < expPitch.length; i++) {
      const e = expPitch[i];
      const a = actPitch[i];
      if (e.midi !== a.midi) {
        pitchDiff.push({
          track: e.track,
          measure: e.measure,
          string: e.string,
          startTick: e.startTick,
          fret: e.fret,
          midi: e.midi,
          actualMidi: a.midi,
          delta: a.midi - e.midi,
        });
      }
    }
  } else {
    // 数量都不一样时逐对比没有意义，交给 missing/extra 报
    pitchDiff.push({
      track: -1,
      measure: -1,
      note: `音高无法逐对比对：IR ${expPitch.length} 个音 vs GP ${actPitch.length} 个音`,
    });
  }

  // 每轨的小节时值都要对：只查第一轨的话，其余轨"少写四个八分"完全看不见。
  const barMismatch = [];
  act.barTicks.forEach((ticks, ti) => {
    ticks.forEach((t, i) => {
      const expected = expBars[ti]?.[i];
      if (expected === undefined || Math.abs(t - expected) <= 0.5) return;
      barMismatch.push({ track: ti, measure: i + 1, actual: t, expected });
    });
  });

  const byTrack = (list) => ir.tracks.map((_, ti) => list.filter((x) => x.track === ti).length);
  const total = exp.size;
  const okCount = total - missing.length - fretDiff.length;
  const report = {
    gp: gpPath,
    ir: irPath,
    notesExpected: total,
    notesInGp: act.byKey.size,
    matched: okCount,
    accuracy: total ? +(okCount / total).toFixed(4) : 0,
    missing,
    extra,
    fretDiff,
    techDiff,
    pitchDiff,
    barMismatch,
    missingByTrack: byTrack(missing),
    extraByTrack: byTrack(extra),
    title: act.score.title,
    bars: act.score.masterBars.length,
    tracks: act.score.tracks.length,
    tracksInIr: ir.tracks.length,
    trackInfo: act.trackInfo,
  };

  const outPath = gpPath.replace(/\.gp$/i, '.verify.json');
  fs.writeFileSync(outPath, JSON.stringify(report, null, 2), 'utf8');

  console.log(
    `回读    : title="${report.title}" bars=${report.bars} tracks=${report.tracks}` +
      (report.tracksInIr !== report.tracks ? `（IR 里是 ${report.tracksInIr} 轨！）` : '')
  );
  report.trackInfo.forEach((t, ti) => {
    const bad =
      (report.missingByTrack[ti] || 0) + (report.extraByTrack[ti] || 0);
    console.log(
      `  轨 ${ti + 1}    : ${t.name} bars=${t.bars} 弦=${t.tuning.length} ` +
        `tab=${t.showTablature} 调弦=${JSON.stringify(t.tuning)}` +
        (bad ? `  ← 缺失/多余 ${bad}` : '')
    );
  });
  console.log(`音符    : ${okCount}/${total} 命中 (${(report.accuracy * 100).toFixed(1)}%)，GP 内共 ${report.notesInGp} 个音`);
  console.log(`差异    : 缺失 ${missing.length} / 多余 ${extra.length} / 品位错 ${fretDiff.length} / 音高错 ${pitchDiff.length} / 技巧错 ${techDiff.length} / 小节时值 ${barMismatch.length}`);
  for (const m of missing.slice(0, 5)) console.log(`  MISS t${m.track + 1} m${m.measure + 1} s${m.string} f${m.fret} @${m.startTick}`);
  for (const e of extra.slice(0, 5)) console.log(`  EXTRA t${e.track + 1} m${e.measure + 1} s${e.string} f${e.fret} @${e.startTick}`);
  for (const f of fretDiff.slice(0, 5)) console.log(`  FRET t${f.track + 1} m${f.measure + 1} s${f.string} ir=${f.fret} gp=${f.actualFret}`);
  for (const p of pitchDiff.slice(0, 5)) {
    if (p.note !== undefined) {
      console.log(`  PITCH ${p.note}`);
    } else {
      console.log(`  PITCH t${p.track + 1} m${p.measure + 1} s${p.string} f${p.fret} ir=${p.midi} gp=${p.actualMidi} (${p.delta > 0 ? '+' : ''}${p.delta})`);
    }
  }
  for (const t of techDiff.slice(0, 5)) console.log(`  TECH t${t.track + 1} m${t.measure + 1} s${t.string} @${t.startTick} 缺=${t.missing} 多=${t.extra}`);
  for (const b of barMismatch.slice(0, 5)) console.log(`  BAR  t${b.track + 1} m${b.measure} gp=${b.actual} expect=${b.expected}`);
  console.log(`报告    : ${outPath}`);

  const bad =
    missing.length + extra.length + fretDiff.length + pitchDiff.length + techDiff.length + barMismatch.length;
  process.exit(bad === 0 ? 0 : 1);
}

main();
