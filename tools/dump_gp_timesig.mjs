#!/usr/bin/env node
/**
 * 一次性对账工具：从 .gp 里读每个小节的拍号（ground truth）。
 * 用法: node tools/dump_gp_timesig.mjs <a.gp> [b.gp ...]
 */
import fs from 'node:fs';
import * as alphaTab from '@coderline/alphatab';

for (const file of process.argv.slice(2)) {
  const score = alphaTab.importer.ScoreLoader.loadScoreFromBytes(
    new Uint8Array(fs.readFileSync(file)),
    new alphaTab.Settings()
  );
  console.log(`\n=== ${file}  轨道 ${score.tracks.length}`);
  for (const track of score.tracks) {
    const staff = track.staves?.[0];
    const runs = [];
    for (const [i, bar] of (staff?.bars ?? []).entries()) {
      const mb = bar.masterBar;
      const sig = `${mb.timeSignatureNumerator}/${mb.timeSignatureDenominator}`;
      const last = runs[runs.length - 1];
      if (last && last.sig === sig) last.to = i + 1;
      else runs.push({ sig, from: i + 1, to: i + 1 });
    }
    console.log(
      `  [${track.name}] ${runs.length} 段: ` +
        runs.map((r) => `${r.sig} @${r.from}-${r.to}`).join('  ')
    );
  }
}
