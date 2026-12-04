# PDF → Guitar Pro 技术预览版 v0.1.0

把矢量 PDF 六线谱还原成结构化音乐数据（ScoreIR），再导出成 Guitar Pro 能直接打开的 `.gp` 文件。

> **这是技术预览版（v0.1.0），用于内部测试和收集反馈，不是正式产品。**
> 它能跑通完整链路并逐音反向核对，但只覆盖一部分谱型（见文末「已知边界」）。

---

## 一、这是什么 / 能做什么

```
矢量 PDF 六线谱 ──抽取──▶ ScoreIR(结构化 JSON) ──导出──▶ .gp (Guitar Pro 7+)
                                                    └──▶ 回读校验（逐音对账）
```

- **输入**：矢量 + 文字层的 PDF 六线谱（TAB 谱，支持纯 TAB、五线谱+TAB 成对排版、多轨总谱）。
- **输出**：
  - `*.ir.json` — 结构化的 ScoreIR（音符、弦、品、时值、技巧、小节时值，带 bbox 和置信度）
  - `*.overlay.png` — 标注图（绿=高置信，黄=中，红=需人工确认）
  - `*.gp` — Guitar Pro 7+ 文件
  - `*.export.json` — 导出报告（补了几处休止、哪些时值降级、哪些技巧丢了）
  - `*.verify.json` — 回读校验明细
- **核心设计原则**：中间表示（IR）是唯一真相，每一份导出都能反向核对，**出错会告诉你错在哪，不静默修补**。

## 二、30 秒跑通

### 环境要求

| 依赖 | 版本 | 用途 |
|---|---|---|
| Python | 3.9+ | 抽取、版式分析 |
| Node.js | 18+ | 导出 `.gp`、回读校验 |

### 安装 + 首次运行

```bash
# 1. 安装 Python 依赖
pip install -r requirements.txt

# 2. 安装 Node 依赖（导出 .gp 需要）
npm install

# 3. 跑一份自带的测试谱（抽取 → IR → .gp → 回读校验，一条命令）
python main.py fixtures/fixture_tab.pdf --gp
```

或者用一键脚本（会自动装依赖）：

```bash
# Windows
run.bat fixtures\fixture_tab.pdf --gp

# macOS / Linux
./run.sh fixtures/fixture_tab.pdf --gp
```

> 提示：如果机器上有多个 Python 环境，脚本会优先用 `PYTHON` 环境变量指定的解释器：
> `set PYTHON=C:\path\to\python.exe`（Windows）或 `export PYTHON=/path/to/python`（macOS/Linux）。

### 跑你自己的谱

```bash
python main.py 你的谱.pdf              # 只出 IR + 标注图
python main.py 你的谱.pdf --gp         # 顺带导出 .gp 并回读校验
python main.py 你的谱.pdf --out my_out --no-overlay
```

跑完后看 `out/你的谱.ir.json`、`out/你的谱.overlay.png`、`out/你的谱.gp`。

### 在浏览器里看、听结果

```bash
python tools/make_viewer.py out/你的谱.gp          # 生成预览页
python -m http.server 8931                         # 起本地服务
# 访问 http://127.0.0.1:8931/你的谱.preview.html
```

## 三、已验证的样例谱（可作为回归基线）

这几份真实谱已经整条链路跑通、逐音对账 `真漏抽 = 0`：

| 谱 | 类型 | 结果 |
|---|---|---|
| `fixtures/fixture_tab.pdf` | 自造测试谱（6 弦） | 68/68 音符，休止 8/8，小节 16/16 |
| `Lovesong.pdf` | 四弦贝斯，标准谱+TAB 成对，118 小节 | 793/793 音符，全 0 差异 |
| `10.帽子戏法.pdf` | 四轨总谱 + 变拍号，141 小节 | 2589/2589 命中，拍号 16/16 |
| `01 狗尿馆.pdf` | 纯 TAB 贝斯，含三连音/十六分/线段符梁 | 338/338 = 100% |
| `グッドバイ.pdf` | 含真实三连音（四分/八分/六连音） | 42 个 tuplet beat 逐拍吻合 |

> 说明：这几份谱在开发机上位于 `D:/Desktop/贝斯谱/` 下，未随仓库分发（涉及版权）。测试时请用你自己的 PDF。

## 四、已修 / 未修的完整边界

### ✅ 已支持

- **谱型**：6 弦吉他 TAB、4 弦贝斯 TAB、五线谱+TAB 成对排版、纯数字 TAB（时值借用上方五线谱）、多轨总谱（按轨拆分，鼓的 5 线谱自动跳过）。
- **时值**：全音符/二分/四分/八分/十六分/三十二分、附点、八分/四分/十六分三连音、六连音、休止符（字形 + 矩形 + 推断 + 整小节四种来源）。
- **技巧**：击弦/勾弦（h/p）、滑音（slide up/down）、揉弦、闷音（dead note / X 符头）。
- **拍号**：从 PDF 读（SMuFL 字形或文字层 `n/m`），沿小节继承、重算时间轴；支持变拍号、跨页变拍号、系统中间变拍号。
- **多轨**：轨名缩写识别（`L. Gtr.` / `B. Guit.` / `Drs.`），某轨缺谱表时补空小节占位。
- **每份导出都能反向核对**：`.gp` 重新读回，逐音对账（弦、品、音高、技巧、小节时值），差异全列出。

### ❌ 已知边界（预览版不处理）

| 边界 | 现状 |
|---|---|
| **扫描件 / 图片 PDF** | 只处理「矢量 + 文字层」的 A 类 PDF。扫描件走 `route=raster` 并**明确报错**，不硬猜。 |
| **`.gp` 未在真实 Guitar Pro 里打开过** | 只有 alphaTab 的 `Gp7Importer` 读回校验通过。本机没装 GP，**这一步需人工确认一次**（发布前最高优先级）。 |
| **反复记号 / 多声部 / 变调夹 / 特殊调弦** | 不处理。 |
| **跨页 tie 的召回** | 跨小节 tie 已支持（13 处验证），但「跨页 + PDF 两端都没画 tie 弧」的那一处是硬边界（m84→85），无法靠几何召回。 |
| **门限普适性** | 门限是按 4~5 份不同来源的谱量出来的，没覆盖 MuseScore/Dorico 导出、带反复记号的、扫描件等更多来源。 |
| **闷音和弦（X + 品位）** | 纯闷音 `x` 已支持；「X 记号 + 品位数字」的闷音和弦（如 `X14`）暂不合并成一个和弦。 |
| **图形符头（近圆形空心描边）** | 贝斯谱里「近圆形空心描边符头」（w≈h≈9.7，无 SMuFL 码位）的整小节长音识别缺失，如 Bass m50-52（3/4 小节末长音和弦）会退化。只认「窄高椭圆圈」和 SMuFL 字符码位两类符头。 |
| **图形符尾（3/8 短拍单音）** | 3/8 拍单音的图形符尾识别缺失（如 m56 的八分音符），短拍号下个别单音时值会降级。图形符尾/符梁的几何重建是系统性缺口，非单点门限问题。 |

### 已知记谱差异（非 bug，无需修）

对账时可能出现「真漏抽 = 0，但音符数对不上」的情况，通常是 **PDF 原谱 vs GP 真值的记谱差异**，不是抽取错误：

- **tie 展开差异**：GP 把「四分 tie 全音符」记成 2 个 note，抽取器正确合并成 1 个音。
- **等音高不同把位**：GP 高把位（弦1品24=E4）vs PDF 低把位（弦6品0=E4）。
- **真值重复记谱**：GP 把「全音符和弦」又记了一遍「同音高重复四分」（转制残留幽灵音）。

## 五、怎么判断「你的谱抽对没有」

1. **先看标注图** `out/你的谱.overlay.png`：红/黄框 = 需人工确认的点。
2. **看回读校验**：`python main.py 你的谱.pdf --gp` 末尾的「差异」行，全 0 才是干净的。
3. **有 GP 真值可对账**：`python tools/verify_against_gp.py 你的谱.pdf 真值.gp`，只有 `真漏抽 > 0` 才需要修代码。
4. **检查谱表/拍号**：`python tools/probe_staff_kind.py 你的谱.pdf` 看「归跳过谱表 / 孤立线」是不是 0。

## 六、给测试者的反馈清单

跑完你的谱后，请告诉我这几件事（这决定下一版修什么）：

1. 你的 PDF 是哪个软件导出的（Guitar Pro / MuseScore / Finale / Sibelius / 其他）？
2. 是矢量 PDF 还是扫描件？（扫描件目前直接报错，是预期行为）
3. 音符数 / 时值 / 技巧 哪一类错得最多？具体哪一小节？
4. `.gp` 在你的 Guitar Pro 里能不能正常打开、听起来对不对？
5. 有没有遇到「不报错但结果错」的静默问题？（这是最需要你帮忙抓的）

---

## 附：完整回归测试清单

发布前跑一遍，确保没改坏：

```bash
python tools/evaluate.py                    # 抽取准确率（对照标准答案）
python tools/test_export.py                 # 导出器异常路径（8 用例）
python tools/probe_triplet.py               # 三连音
python tools/probe_beam_side.py             # 符梁朝向/层数
python tools/probe_tie_arc.py               # 连音弧
python tools/probe_rect_rest.py             # 矩形休止符
python tools/probe_tie_notehead.py          # 符头码位 -> 时值
python tools/probe_single_bar_rest.py       # 单小节补休止
python tools/probe_timesig.py               # 拍号 + 时间轴
python tools/probe_staff_kind.py            # 谱表类型判据
python tools/probe_smufl_rest.py            # 休止符字形码位
python tools/probe_systems.py               # 多轨拆分
```

全绿（每项「全部通过」）才算可发布。
