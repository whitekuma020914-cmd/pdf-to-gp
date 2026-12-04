"""量真实 .gp 渲染稿里「休止符矩形」的几何，用来标定 symbols.py 里的门限。

做法：让 alphaTab 把真实 .gp 渲染成 SVG，再用 boundsLookup 找到每个
「二分休止 / 全休止」那一拍的屏幕矩形，把落在里面的元素（path/rect/text）
按屏幕坐标量出来。屏幕坐标用 getBoundingClientRect()，SVG 自己的变换由浏览器
负责，省得在「局部坐标 / 布局坐标 / 滚动偏移」之间来回换算出错。

结果 POST 到 tools/_sink.py（端口 8932），落到 out/_dump.json。

用法：
    python tools/_sink.py            # 另一个终端
    python tools/measure_rest_rect.py "C:/Users/lenovo/Downloads/莱卡.gp"
"""

from __future__ import annotations

import base64
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AT = "./node_modules/@coderline/alphatab/dist"

TEMPLATE = """<!DOCTYPE html><html><head><meta charset="utf-8">
<style>
body{{font:12px monospace;margin:0}}
#score{{width:1200px}}
#out{{position:fixed;top:0;left:0;right:0;max-height:40vh;overflow:auto;background:#ffd;
     z-index:9999;margin:0;padding:4px;font-size:11px;white-space:pre-wrap}}
</style>
</head><body>
<pre id="out">--</pre>
<div id="score"></div>
<script type="module">
import * as at from '{at}/alphaTab.mjs';

const out = document.getElementById('out');
const log = (s) => {{ out.textContent += "\\n" + s; }};
window.addEventListener('error', e => log('WINERR ' + e.message));

const bytes = Uint8Array.from(atob('{b64}'), c => c.charCodeAt(0));
const api = new at.AlphaTabApi(document.getElementById('score'), {{
  core: {{
    scriptFile: new URL('{at}/alphaTab.mjs', location.href).href,
    fontDirectory: new URL('{at}/font/', location.href).href,
    includeNoteBounds: true,
    enableLazyLoading: false,
    logLevel: 'none'
  }},
  player: {{ enablePlayer: false }},
  display: {{ layoutMode: 'page', staveProfile: 3, scale: 1.0 }},
  notation: {{ rhythmMode: 0 }}
}});
api.error.on(e => log('ERR ' + (e && e.message ? e.message : e)));
api.scoreLoaded.on(s => log('scoreLoaded bars=' + s.masterBars.length));
log('api created');

// 屏幕坐标下，某一拍矩形里有哪些元素
function probeBeat(vbScreen, all) {{
  const [X0, Y0, X1, Y1] = vbScreen;
  const hits = [];
  for (const e of all) {{
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    if (cx < X0 - 3 || cx > X1 + 3) continue;
    if (cy < Y0 - 4 || cy > Y1 + 4) continue;
    const tag = e.tagName;
    const fill = tag === 'text' ? '-' : getComputedStyle(e).fill;
    hits.push([tag, +r.width.toFixed(2), +r.height.toFixed(2),
               +(r.left - X0).toFixed(1), +(r.top - Y0).toFixed(1),
               fill, (e.textContent || '').trim().slice(0, 6),
               tag === 'path' ? (e.getAttribute('d') || '').slice(0, 40) : '']);
  }}
  return hits;
}}

function collect() {{
  const lookup = api.boundsLookup;
  if (!lookup) return null;
  const all = [...document.querySelectorAll('#score svg path, #score svg rect, #score svg text')];
  // 谱表线：屏幕上又扁又长
  const lines = [];
  for (const e of all) {{
    if (e.tagName === 'text') continue;
    const r = e.getBoundingClientRect();
    if (r.height <= 2.6 && r.width >= 200) lines.push(+((r.top + r.height / 2)).toFixed(2));
  }}
  const uniqLines = [...new Set(lines)].sort((a, b) => a - b);

  const beats = [];
  const rr = document.getElementById('score').getBoundingClientRect();
  for (const track of api.score.tracks) {{
    for (const staff of track.staves) {{
      for (const [bi, bar] of staff.bars.entries()) {{
        for (const v of bar.voices) {{
          for (const bt of v.beats) {{
            if (!bt.isRest) continue;
            const dn = at.model.Duration[bt.duration];
            if (dn !== 'Whole' && dn !== 'Half') continue;
            const bb = lookup.findBeat(bt);
            if (!bb) {{ beats.push({{ bar: bi + 1, dur: dn, noBounds: true }}); continue; }}
            const vb = bb.visualBounds;
            const sc = [rr.left + vb.x, rr.top + vb.y, rr.left + vb.x + vb.w, rr.top + vb.y + vb.h];
            beats.push({{ bar: bi + 1, dur: dn, t: track.name.slice(0, 10),
                          vb: [+vb.w.toFixed(1), +vb.h.toFixed(1)],
                          el: probeBeat(sc, all) }});
          }}
        }}
      }}
    }}
  }}
  return {{ lines: uniqLines, beats, total: all.length }};
}}

api.renderFinished.on(async () => {{
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  await sleep(700);
  let data = null;
  try {{ data = collect(); }} catch (e) {{ log('COLLECTERR ' + e.message); }}
  if (!data) {{ log('GIVEUP no lookup'); return; }}
  log('lines=' + data.lines.length + ' beats=' + data.beats.length +
      ' withBounds=' + data.beats.filter(b => !b.noBounds).length + ' els=' + data.total);
  const r = await fetch('/dump', {{ method: 'POST', body: JSON.stringify(data) }});
  log('posted ' + r.status);
}});
api.load(bytes);
</script></body></html>
"""


def main() -> None:
    gp = Path(sys.argv[1])
    b64 = base64.b64encode(gp.read_bytes()).decode()
    (ROOT / "out").mkdir(exist_ok=True)
    (ROOT / "_measure.html").write_text(TEMPLATE.format(at=AT, b64=b64), encoding="utf-8")
    print("wrote _measure.html -> http://127.0.0.1:8932/_measure.html")


if __name__ == "__main__":
    main()
