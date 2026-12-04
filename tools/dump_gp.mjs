#!/usr/bin/env node
/**
 * 把 .gp 回读成 JSON，用于人工验收与对账。
 *
 * 只做一件事：告诉调用方「这个文件里，每个小节实际有多少拍、每拍多长」。
 * 不复用导出器的任何逻辑 —— 否则测出来的只是自己和自己一致。
 *
 * 用法：
 *   node tools/dump_gp.mjs out/fixture_tab.gp
 */
import fs from 'node:fs';
import * as alphaTab from '@coderline/alphatab';

const { model } = alphaTab;

// alphaTab 的 Duration 枚举值是 1/2/4/8/16/32/64（分母），换算成 480 ppq 的 tick
const TICKS = { 1: 1920, 2: 960, 4: 480, 8: 240, 16: 120, 32: 60, 64: 30 };
const DOTS = { 0: 1, 1: 1.5, 2: 1.75 };

function durationName(d) {
  for (const k of Object.keys(model.Duration)) {
    if (model.Duration[k] === d) return k;
  }
  return String(d);
}

const file = process.argv[2];
if (!file) {
  console.error('用法: node tools/dump_gp.mjs <file.gp>');
  process.exit(2);
}

const score = alphaTab.importer.ScoreLoader.loadScoreFromBytes(
  new Uint8Array(fs.readFileSync(file)),
  new alphaTab.Settings()
);

const out = { file, title: score.title, tracks: [] };

for (const track of score.tracks) {
  const staff = track.staves?.[0];
  const bars = [];
  // stringTuning.tunings：alphaTab 口径，数组[0] 对应 string 1（最低音弦）。
  // 输出时附上，供对账脚本做「弦号翻转 + 音高比对」，否则只能用默认调弦猜。
  const tuning = staff?.stringTuning?.tunings ?? [];
  for (const [i, bar] of (staff?.bars ?? []).entries()) {
    const voice = bar.voices?.[0];
    const beats = (voice?.beats ?? []).map((b) => ({
      dur: durationName(b.duration),
      dots: b.dots || 0,
      isRest: !!b.isEmpty,
      ticks: Math.round(TICKS[b.duration] * DOTS[b.dots || 0]),
      notes: b.notes.map((n) => `${n.string}/${n.isDead ? 'x' : n.fret}`),
      // realValue 是 alphaTab 按「弦号 + 调弦」算出的绝对音高。
      // 这是唯一能证明弦号没被镜像的字段：镜像时它必然差 12 的倍数。
      midis: b.notes.map((n) => n.realValue),
    }));
    bars.push({
      measure: i + 1,
      ticks: beats.reduce((a, b) => a + b.ticks, 0),
      beats,
    });
  }
  out.tracks.push({ name: track.name, tuning, bars });
}

console.log(JSON.stringify(out, null, 1));
