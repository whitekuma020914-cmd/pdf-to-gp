"""把 .gp 包成一个可直接在浏览器里看/听的预览页。

为什么要有这个东西：`.gp` 是二进制，改完看不到就等于没验证。这个页面把 .gp
以 base64 内嵌进 HTML，用 alphaTab 在浏览器里渲染成六线谱 —— 和 Guitar Pro
打开是同一份数据，所以"能显示成什么样"可以直接肉眼检查。

    python tools/make_viewer.py out/fixture_tab.gp
    python tools/make_viewer.py out/fixture_tab.gp --html out/preview.html
"""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AT_DIST = "node_modules/@coderline/alphatab/dist"

TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{title} · Guitar Pro 预览</title>
<style>
  :root {{
    --bg:#f6f7f9; --panel:#ffffff; --ink:#1c2024; --muted:#6b7280;
    --line:#e3e6ea; --accent:#2f6fed; --warn:#b45309;
  }}
  * {{ box-sizing:border-box; }}
  body {{
    margin:0; background:var(--bg); color:var(--ink);
    font:14px/1.55 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  }}
  header {{
    position:sticky; top:0; z-index:5; background:rgba(246,247,249,.92);
    backdrop-filter:blur(8px); border-bottom:1px solid var(--line); padding:14px 22px;
  }}
  h1 {{ font-size:16px; margin:0 0 8px; font-weight:600; letter-spacing:.2px; }}
  .chips {{ display:flex; gap:8px; flex-wrap:wrap; }}
  .chip {{
    font-size:12px; color:var(--muted); background:var(--panel);
    border:1px solid var(--line); border-radius:999px; padding:3px 10px;
  }}
  .chip b {{ color:var(--ink); font-weight:600; }}
  .chip.ok {{ color:#0f766e; border-color:#bfe3dd; background:#f0fbf8; }}
  .chip.warn {{ color:var(--warn); border-color:#f0dcbf; background:#fffaf0; }}
  .bar {{ display:flex; gap:10px; align-items:center; margin-top:10px; }}
  button {{
    font:inherit; font-size:13px; padding:7px 16px; border-radius:8px; cursor:pointer;
    border:1px solid var(--line); background:var(--panel); color:var(--ink);
  }}
  button:hover {{ border-color:#c9ced5; }}
  button.primary {{ background:var(--accent); border-color:var(--accent); color:#fff; }}
  button.primary:hover {{ filter:brightness(1.06); }}
  .hint {{ font-size:12px; color:var(--muted); }}
  main {{ padding:22px; }}
  #score {{
    background:var(--panel); border:1px solid var(--line); border-radius:12px;
    padding:8px; min-height:240px;
  }}
  #err {{
    display:none; margin:14px 0 0; padding:12px 14px; border-radius:10px;
    background:#fff6f6; border:1px solid #f3d0d0; color:#a12a2a; font-size:13px; white-space:pre-wrap;
  }}
  ul {{ margin:8px 0 0; padding-left:18px; font-size:13px; color:var(--muted); }}
</style>
</head>
<body>
<header>
  <h1>{title}</h1>
  <div class="chips">{chips}</div>
  <div class="bar">
    <button id="play" class="primary">播放</button>
    <button id="zoomout">缩小</button>
    <button id="zoomin">放大</button>
    <span class="hint" id="hint">{hint}</span>
    <span class="hint" id="status">加载中…</span>
  </div>
</header>
<main>
  <div id="score"></div>
  <div id="err"></div>
  {notes}
</main>

<script type="module">
import * as at from '{alphatab}/alphaTab.mjs';

const gpBytes = Uint8Array.from(atob("{b64}"), c => c.charCodeAt(0));
const err = document.getElementById('err');
const statusEl = document.getElementById('status');
const say = (m) => {{ statusEl.textContent = m; }};
const showErr = (m) => {{ err.style.display = 'block'; err.textContent = m; say('失败'); }};

// alphaTab 会把 scriptFile 当成"脚本自己的 URL"去起 Worker，
// 路径不对的话整个加载会静默卡住，所以这里先兜住全局错误，别让它无声失败
window.addEventListener('error', (e) => showErr('脚本错误: ' + (e.message || e.type)));
window.addEventListener('unhandledrejection', (e) => showErr('未处理的 Promise: ' + (e.reason && e.reason.message ? e.reason.message : e.reason)));

try {{
  const api = new at.AlphaTabApi(document.getElementById('score'), {{
    core: {{
      // 必须给绝对 URL：alphaTab 会把 scriptFile 当成"自己所在的脚本"去起 Worker，
      // 拿到相对路径时整个加载会静默卡住，且不报错
      scriptFile: new URL('{alphatab}/alphaTab.mjs', location.href).href,
      fontDirectory: new URL('{alphatab}/font/', location.href).href
    }},
    player: {{
      enablePlayer: true,
      soundFont: new URL('{alphatab}/soundfont/sonivox.sf2', location.href).href
    }},
    // staveProfile 是**枚举数字**，不是字符串：传 'tab' 查不到 (Map key 是 3)。
    // 3 = StaveProfile.Tab（只画六线谱）
    display: {{ layoutMode: 'page', staveProfile: 3, scale: 1.0 }},
    // rhythmMode 默认是 Automatic(3)：因为这里关掉了五线谱，它会把节奏符干直接
    // 画到 TAB 上 —— 数字被顶到线的上方、下面拖一条长符干，看起来像"音符掉出谱表"。
    // 0 = Hidden：只留居中在线上的品位数字，和 Guitar Pro 的默认样子一致。
    notation: {{ rhythmMode: 0 }}
  }});

  let barTotal = 0;
  api.error.on((e) => showErr('渲染失败: ' + (e && e.message ? e.message : e)));
  api.scoreLoaded.on((s) => {{
    document.title = (s.title || '未命名') + ' · Guitar Pro 预览';
    barTotal = s.masterBars.length;
    say(`已载入 ${{s.tracks.length}} 轨 / ${{barTotal}} 小节，渲染中…`);
  }});
  api.renderFinished.on(() => {{
    const svgs = document.querySelectorAll('#score svg').length;
    say(`渲染完成 · ${{barTotal}} 小节 · ${{svgs}} 个图形层`);
  }});
  api.load(gpBytes);

  const btn = document.getElementById('play');
  btn.onclick = () => {{
    api.playPause();
    btn.textContent = api.playerState === 1 ? '播放' : '暂停';
  }};
  api.playerStateChanged.on((a) => {{
    btn.textContent = a.state === 1 ? '暂停' : '播放';
  }});

  let scale = 1.0;
  const applyScale = () => {{ api.settings.display.scale = scale; api.updateSettings(); api.render(); }};
  document.getElementById('zoomin').onclick = () => {{ scale = Math.min(1.6, scale + 0.1); applyScale(); }};
  document.getElementById('zoomout').onclick = () => {{ scale = Math.max(0.6, scale - 0.1); applyScale(); }};
}} catch (e) {{
  showErr('alphaTab 加载失败（需要 node_modules 里已安装 @coderline/alphatab）: ' + e.message);
}}
</script>
</body>
</html>
"""


def build(gp_path: Path, html_path: Path) -> Path:
    gp = gp_path.read_bytes()
    stem = gp_path.stem

    # alphaTab 的 js/字体/音色库都在 node_modules 里，按 html 所在位置算相对路径，
    # 这样无论页面被放在项目根还是 out/ 下都能加载。
    # 注意必须带 "./" —— 浏览器会把不带点的 "node_modules/..." 当裸模块名直接拒绝，
    # 而且失败时不抛任何可捕获的错误，页面只是永远停在"加载中"。
    at_prefix = os.path.relpath(ROOT / AT_DIST, html_path.parent.resolve()).replace("\\", "/")
    if not at_prefix.startswith("."):
        at_prefix = "./" + at_prefix

    # 同目录下的导出报告 / 校验报告，有就带上，让预览页能显示"哪些地方是猜的"
    rep_path = gp_path.with_suffix(".export.json")
    ver_path = gp_path.with_suffix(".verify.json")
    export_rep = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.exists() else {}
    verify_rep = json.loads(ver_path.read_text(encoding="utf-8")) if ver_path.exists() else {}

    chips = [
        f"<span class='chip'><b>{export_rep.get('tracks', '?')}</b> 轨</span>",
        f"<span class='chip'><b>{export_rep.get('measures', '?')}</b> 小节</span>",
        f"<span class='chip'><b>{export_rep.get('notes', '?')}</b> 音符</span>",
        f"<span class='chip'><b>{len(gp) / 1024:.1f}</b> KB</span>",
    ]
    if verify_rep:
        acc = verify_rep.get("accuracy", 0) * 100
        cls = "ok" if verify_rep.get("notesExpected") == verify_rep.get("matched") else "warn"
        chips.append(
            f"<span class='chip {cls}'>回读校验 <b>{verify_rep.get('matched')}/{verify_rep.get('notesExpected')}</b>"
            f"（{acc:.1f}%）</span>"
        )
    rests = export_rep.get("synthesizedRests", [])
    detected = export_rep.get("detectedRests", [])
    if detected:
        chips.append(f"<span class='chip ok'>识别休止 <b>{len(detected)}</b></span>")
    if rests:
        chips.append(f"<span class='chip warn'>补休止 <b>{len(rests)}</b> 处</span>")

    # 把导出报告里"不是从原谱来的"内容摊开写在下面
    notes_block = ""
    lines: list[str] = []
    for r in detected:
        lines.append(
            f"第 {r.get('measure')} 小节 @tick {r.get('startTick')}：谱面上真画了 "
            f"{r.get('ticks')} tick 休止符（来源 {r.get('source')}，信度 "
            f"{r.get('confidence') if r.get('confidence') is not None else '-'}）"
        )
    for r in rests:
        lines.append(f"第 {r.get('measure')} 小节 @tick {r.get('atTick')} 补了 {r.get('ticks')} tick 休止（{r.get('reason')}）")
    for b in export_rep.get("restOnlyBars", []):
        if b.get("restDetected"):
            lines.append(f"第 {b.get('measure')} 小节是整小节休止（原谱上画了全休止符，已识别）")
        else:
            lines.append(f"第 {b.get('measure')} 小节整小节没有音，休止是补出来的，不是识别结果")
    for d in export_rep.get("durationAdjustments", []):
        reason = d.get("reason")
        if reason == "note_shorter_than_beat":
            lines.append(
                f"第 {d.get('measure')} 小节 @tick {d.get('startTick')}：拍声明 {d.get('irTicks')} tick，"
                f"音符只有 {d.get('emittedTicks')} tick，按音符写，差额补休止"
            )
        elif reason == "note_longer_than_beat":
            lines.append(
                f"第 {d.get('measure')} 小节 @tick {d.get('startTick')}：拍只有 {d.get('irTicks')} tick，"
                f"音符却有 {d.get('emittedTicks') or '更长'} tick，按拍长写"
            )
        else:
            lines.append(
                f"第 {d.get('measure')} 小节 {d.get('irTicks')} tick 无法记谱，降级为 {d.get('emittedTicks')} tick"
            )
    for u in export_rep.get("unsupported", []):
        lines.append(u.get("detail", ""))
    for w in export_rep.get("warnings", []):
        lines.append(w)
    if lines:
        items = "".join(f"<li>{x}</li>" for x in lines if x)
        notes_block = f"<div class='hint' style='margin-top:16px'>导出过程需要你知道的事：</div><ul>{items}</ul>"

    html = TEMPLATE.format(
        title=stem,
        chips="".join(chips),
        hint=f"{gp_path.name} · 由 ScoreIR 经 alphaTab Gp7Exporter 生成",
        notes=notes_block,
        alphatab=at_prefix,
        b64=base64.b64encode(gp).decode("ascii"),
    )
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(html, encoding="utf-8")
    return html_path


def main() -> int:
    ap = argparse.ArgumentParser(description="把 .gp 生成浏览器预览页")
    ap.add_argument("gp", help=".gp 文件路径")
    ap.add_argument("--html", help="输出 html 路径（默认放在项目根，便于预览面板直接打开）")
    args = ap.parse_args()

    gp_path = Path(args.gp)
    if not gp_path.exists():
        print(f"找不到 {gp_path}")
        return 2
    html_path = Path(args.html) if args.html else ROOT / f"{gp_path.stem}.preview.html"
    p = build(gp_path, html_path)
    print(f"预览页: {p}  ({p.stat().st_size / 1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
