# HzLoom 初始需求探索与建图对话记录（归档）

> - **对话时间**：2026-12-22 18:35 – 2026-12-23 13:36 (UTC+8)
> - **会话 ID**：`37567ce2-45d5-42e9-915f-6c85a81f66de`
> - **使用技能**：`/grill-with-docs`（`grilling` + `domain-modeling`）、`/wayfinder`、`research`
> - **状态说明**：用户决定重新审视产品需求与实现路径，本会话到此归档；以下记录完整保留了当时做出的假设、决策、参考图、实机环境事实与已创建的外部资产，供新对话中自由保留、修正或推翻。

---

## 一、本机环境事实（可跨方案直接复用）

即使推翻原有产品与技术路径，以下对当前开发机的实测事实依然有效：

- **操作系统**：`Ubuntu 26.04.1 LTS`（AppArmor 5.0.2，`kernel.apparmor_restrict_unprivileged_userns = 1`）
- **CPU / 内存**：16 核 CPU
- **GPU（双显卡）**：
  - 独显：`NVIDIA GeForce RTX 4060 Laptop GPU`（8188 MiB，驱动 `620.73.04`，CUDA UMD `13.5`，`renderD129`）
  - 核显：AMD Raphael（`renderD128`）
- **核心工具链**：
  - `Python 3.14.4`（系统无 `python3.11`/`3.12`/`uv`/`conda`/`docker`）
  - `Node v26.15.0` / `npm 11.21.3`（内置 `node:sqlite` 已验证可用）
  - `FFmpeg 8.0.1`（已内置 `h264_nvenc`、`hevc_nvenc`）
  - 浏览器：系统仅装有 Firefox，无系统级 Chrome/Chromium；未安装 `blender`
- **Ubuntu 26.04 实机调研已验证结论**（完整报告见一次性分支 `research/ubuntu-26-04-compat` 中的 `docs/research/ubuntu-26-04-compat.md`）：
  1. **Python 音频栈**：`torch 2.16.0+cu132`、`demucs 4.1.0`、`librosa 1.1.0`（要求 Python ≥ 3.13）、`numba 0.68.1`、`llvmlite 0.50.0` 均有 Linux x86_64 `cp314` 预编译轮子，用 `uv` 锁定标准 GIL 版 Python 3.14 隔离即可，无需降级到 3.12。
  2. **Playwright 无头 GPU WebGL**：21 个系统依赖库已齐；需处理 AppArmor 5.0.2 userns 限制，并用 NVIDIA Vulkan/EGL/GLX 环境变量钉死独显防止落回 AMD 核显或 SwiftShader。
  3. **Node 26 图像处理**：`sharp@0.35.6` 走 Node-API v9，有预编译二进制、无需 `node-gyp`。
  4. **FFmpeg NVENC 管道与分段拼接**：需加 `setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv` 补全 BT.709 色彩标签；固定 GOP + `-forced-idr 1 -strict_gop 1 -video_track_timescale 60000` 可实现零漂移无损拼接。

---

## 二、参考风格截图

本会话中用户提供的两张目标视觉参考图已保存在同目录 `assets/` 下：

1. **图 1（Avee Player 赛博 HUD 风）**：`./assets/ref-01-cyber-hud.jpg`
   - 模糊动态封面背景 + 背后放射圆环频谱 + 左侧毛玻璃 HUD 方图封面框 + 右侧 `Track Name / Artist / Genre` 信息卡、双层叠加波峰面积频谱与播放进度条。
2. **图 2（插画氛围极简风）**：`./assets/ref-02-anime-ambient.jpg`
   - 全屏高清角色插画底图 + 光晕/光环氛围效果 + 左侧带发光质感的艺术字标题与副标题 + 左下角发光柱状频谱。

---

## 三、本会话产出的仓库与 GitHub 资产清单

- **GitHub 仓库**：`https://github.com/Huy4z/HzLoom`（私有仓库，已初始化推送 `main`）
- **本会话创建的本地文档**（注意：后续其他会话可能已继续修改或新增了 ADR 0008–0010）：
  - `README.md`、`.gitignore`、`docs/agents/issue-tracker.md`
  - `GLOSSARY.md`（10 个初始领域术语：素材包、音频特征集、画面特征集、视觉模块、风格预设、编排剧本、渲染分段、工作流运行、模块工厂、投稿包）
  - `docs/adr/0001-web-gpu-rendering-pipeline.md`
  - `docs/adr/0002-code-first-dag-workflow-engine.md`
  - `docs/adr/0003-stem-separated-audio-profile-default.md`
  - `docs/adr/0004-chunked-deterministic-render.md`
  - `docs/adr/0005-deterministic-pre-analysis-for-weak-llms.md`
  - `docs/adr/0006-filesystem-assets-with-builtin-sqlite.md`
  - `docs/adr/0007-isolated-module-forge-workflow.md`
- **GitHub Wayfinder 地图与子议题**：
  - `#1`（`wayfinder:map`）：HzLoom v0.1 架构与原型规划地图
  - `#2`（`wayfinder:research`，**已关闭**）：Ubuntu 26.04 运行环境兼容性验证（报告在 `research/ubuntu-26-04-compat` 分支）
  - `#3`（`wayfinder:grilling`）：视觉模块接口与音频绑定契约设计
  - `#4`（`wayfinder:grilling`）：DAG 工作流节点图与自定义 LLM 提供商配置规范
  - `#5`（`wayfinder:grilling`）：L3 模块工厂沙盒与验收机制设计
  - `#6`（`wayfinder:prototype`）：参考风格可视化与 NVENC 导出链路原型验证

---

## 四、本会话决策总览（Q1–Q22）

| 轮次 | 编号 | 议题 | 当时结论（新对话中可随时重审/推翻） |
| :--- | :--- | :--- | :--- |
| Round 1 | Q1 | 核心视频内容形态 | 单曲完整版（16:9 横屏，1080p/60fps） |
| Round 1 | Q2 | 主渲染技术路线 | 代码驱动的 GPU 实时图形渲染 + FFmpeg 硬编码（放弃 Blender / 纯 AI 生成视频） |
| Round 1 | Q3 | 视觉美学基调 | 强音频响应视效 + 极简音乐信息层（对标两张参考图） |
| Round 1 | Q4 | 音乐素材输入边界 | 本地音频文件 + 专辑封面 + 背景图输入，不做流媒体爬虫 |
| Round 1 | Q5 | AI Agent 自治边界 | 端到端半自动流水线（预览与 B 站上传两处人工把关）；1–3 天一更；支持多模板组合 |
| Round 1 | Q6 | Agent 编排实现形态 | 优先代码自研轻量编排，参考 n8n / Dify / Coze 设计 |
| Round 2 | Q7 | 渲染引擎具体运行时 | Web 渲染栈（WebGL/Three.js/Canvas2D + CSS HUD）+ 浏览器实时预览 + 离线管道直出 FFmpeg NVENC |
| Round 2 | Q8 | 领域分层模型 | 四层模型：素材包 → 四槽位视觉模块（Background/Visualizer/Overlay/PostFX）→ 风格预设 → 编排剧本 |
| Round 2 | Q9 | Agent 智能分级 | L1（自动导演+宣发）+ L2（对话精修）优先，同时保留 L3（便捷用工作流创建新模块） |
| Round 2 | Q10 | 工作流引擎与交互 | 自研轻量 DAG 节点引擎 + 本地 Web 实时预览与流程追踪工作台 |
| Round 2 | Q11 | 性能与耗时目标 | 放宽至 **3–6 小时内可接受**（不超过 12 小时），优先高容错率与稳定性而非极限速度 |
| Round 2 | Q12 | 音频分析深度 | 默认启用 AI 音轨分离（Demucs 四轨）+ FFT/节拍/段落；保留纯 FFT 快速模式为制作时选项 |
| Round 2 | Q13 | LLM 接入策略 | 统一 OpenAI-Compatible 适配层，支持自定义 LLM 提供商；子 Agent 常配 DeepSeek 等较弱模型 |
| Round 3 | Q14 | L3 创建新视觉模块机制 | 独立「模块工厂」工作流 + 自动编译与无头沙盒冒烟测试自修复 + 人工确认入库 |
| Round 3 | Q15 | 高容错离线渲染策略 | 30 秒分段确定性渲染 + FFmpeg 无损拼接（失败仅重跑单段） |
| Round 3 | Q16 | 弱/纯文本模型防幻觉 | 前置确定性图像分析（画面特征集）+ Zod Schema 校验自修复循环 + 确定性规则兜底 |
| Round 3 | Q17 | 歌词与投稿包范围 | `.lrc` 歌词作为可选 `Overlay` 模块；投稿包固定交付 MP4 + 16:9 封面 + `publish.md` + `render-script.json` |
| Round 3 | Q18 | 本地持久化存储 | 文件系统目录存大文件 + Node 26 内置 `node:sqlite` 存运行状态/日志/断点/预设索引 |
| Round 3 | Q19 | v0.1 初始模块与预设 | 12 个原子视觉模块（4 槽位）+ 2 套对标参考图的风格预设（`cyber-hud`、`anime-ambient`） |
| Round 4 | Q20 | 术语对齐 | 确认 `GLOSSARY.md` 中 10 个核心业务术语 |
| Round 4 | Q21 | Wayfinder 地图终点 | 经 Ubuntu 26.04 实机验证的完整规格 + 参考风格预览与 NVENC 导出原型 |
| Round 4 | Q22 | 议题追踪载体 | 使用 `gh` 在 `Huy4z` 下新建仓库 `HzLoom`，以 GitHub Issues 管理 Wayfinder 地图与子票 |

---

## 五、完整对话逐轮记录

### Turn 1 — 用户初始想法
> `/grill-with-docs` 我想运营一个bilibili账号，主要内容是做音乐可视化，再加上一些酷酷的特效，主要分享我喜欢的音乐，不以盈利和流量大小为目的，顺便搭建我的ai agent工作流，你有什么头绪吗

**Agent 动作与回复要点**：
- 探测本机硬件与工具链（16 核 CPU、RTX 4060 Laptop 8GB、`ffmpeg`/`python3`/`node` 已有，无 `blender`，工作区为空）。
- 发起 **Round 1（Q1–Q6）**：围绕核心视频形态、主渲染路线、视觉美学基调、音乐素材输入边界、AI Agent 自治边界、工作流实现形态给出选项与推荐。

### Turn 2 — 用户回复 Round 1 并上传两张参考图
> Q1：A，我可以截张图给你看看我想做的大概长什么样。
> Q2：A，其实我本来想试一下blender的，但是你说我的配置不太够，那就按你说的来做。
> Q3：A，大概就像我给你的截图那样
> Q4：A
> Q5：A，频率大概是一到三天发一个，我目前想的工作流是我提供音频文件和专辑封面背景图片等素材，然后可以选取几个模版进行组合，最后可以合成得到一个完整的视频，中间用时不能太久。
> Q6：优先A，可以参考 n8n / Dify / Coze 等的框架和代码实现
>
> *(附两张参考图：`assets/ref-01-cyber-hud.jpg` 与 `assets/ref-02-anime-ambient.jpg`)*

**Agent 动作与回复要点**：
- 拆解两张参考图的视觉结构（图 1 Avee Player 赛博 HUD 风；图 2 角色插画 + 光晕 + 艺术字 + 发光柱状频谱）；澄清 RTX 4060 8GB 也能跑 Blender EEVEE，但代码驱动实时分层渲染在速度和模板组合灵活性上更契合目标。
- 发起 **Round 2（Q7–Q13）**：渲染引擎具体运行时、四层领域模型拆解、Agent 智能边界（L1/L2/L3）、工作流引擎与本地 Web 工作台形态、三段耗时目标、音频分析深度、LLM 接入策略。

### Turn 3 — 用户回复 Round 2
> Q7 Q8：yes
> Q9：我认为三个都要，首先专注L1和L2，但是我想要创建新的模版的时候我可以便捷地使用这个工作流来创建模版，L3的具体问题你之后再来grill我
> Q10：A，其实我并不太了解DAG是什么，就按你认为的最佳实践来做
> Q11：事实上我认为3到6小时出结果内我都能接受，我希望不要将时间拉长到12个小时甚至更多，并不一定需要几分钟内出结果，这在我看来有些太过严苛了。时间放长一点，我们可以保证足够高的容错率
> Q12：最好是B，A可以作为一个制作时的选项
> Q13：A，一般来说子agent会配置deepseek等能力较弱的llm，工作流应当可以自定义llm提供商

**Agent 动作与回复要点**：
- 落盘初版 `GLOSSARY.md` 与 `docs/adr/0001`–`0003`；用大白话解释 DAG，并按术语区分“保存新风格预设”与“创建新视觉模块”。
- 发起 **Round 3（Q14–Q19）**：L3 独立模块工厂工作流、30 秒分段确定性渲染、面向弱/纯文本模型的前置图像分析+Schema 校验兜底、可选歌词与四件套投稿包、文件系统+SQLite 持久化、v0.1 12 模块 + 2 预设范围。

### Turn 4 — 用户回复 Round 3、要求对齐术语、提醒 Ubuntu 26.04 并调用 `/wayfinder`
> `/wayfinder`
> Q14~19 全部yes。已经涉及到了非常多的专业名词，我认为我们需要对齐一下我们的language。
> 有一点我觉得要提醒一下，我的电脑系统为ubuntu26.04，可能存在部分组件不支持的情况，你需要避开。如果你已经考虑到了，那么就忽略我这句话。

**Agent 动作与回复要点**：
- 实机检测 Ubuntu 26.04.1 LTS 环境（`Python 3.14.4`、`Node v26.15.0`、`node:sqlite` 可用、FFmpeg 支持 `h264_nvenc/hevc_nvenc`、NVIDIA 驱动 `620.73.04`、仅 Firefox 无 Chrome）。
- 更新 `GLOSSARY.md` 并落盘 `docs/adr/0004`–`0007`。
- 输出「Ubuntu 26.04 实机体检与避坑清单」与「大白话术语总表（10 个核心业务词 + 6 个工程黑话对照）」。
- 按 `/wayfinder` 流程发起 **Round 4（Q20–Q22）**：确认术语表、Wayfinder 地图终点、以及追踪载体与 5 张首期子票骨架。

### Turn 5 — 用户确认并指定使用 GitHub `Huy4z/HzLoom`
> Q20 and Q21，yes
> Q22，你可以使用gh，我绑定了一个Huy4z的账号，在这个账号上创建一个HzLoom的新项目然后把相关的东西和操作全放进这个仓库里面，比如创建issue工单和提pr什么的。

**Agent 动作与回复要点**：
- 初始化本地 Git 仓库并推送初始文档到私有仓库 `Huy4z/HzLoom`。
- 创建 `wayfinder:*` 标签、总地图 `#1` 与 5 张原生子议题 `#2`–`#6`，挂载 `#6` 受 `#2`、`#3` 阻塞的原生依赖。
- 派发后台调研子 Agent 解决 `#2`（Ubuntu 26.04 运行环境兼容性验证）；子 Agent 在一次性分支 `research/ubuntu-26-04-compat` 产出实测报告、关闭 `#2` 并更新总地图 `#1`。

### Turn 6 — 用户决定暂停并重审产品需求与实现路径
> 我认为我需要重新审视一下这个产品的需求和实现路径，本条对话到此结束，接下来我要在新对话里重新开始。
> 把本对话的所有记录放在工作区。然后你可以告诉我我应该如何在新对话里面重新开始。
