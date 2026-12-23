# HzLoom 2.0 实施计划与架构路线图

- **权威规格书**：GitHub Issue [#10](https://github.com/Huy4z/HzLoom/issues/10)（`ready-for-agent`）
- **视觉对标参考**：
  - 风格 1（赛博 HUD 风）：[ref-01-cyber-hud.jpg](../assets/ref-01-cyber-hud.jpg)
  - 风格 2（插画氛围光效风）：[ref-02-anime-ambient.jpg](../assets/ref-02-anime-ambient.jpg)
- **本机已验证环境基线**：Ubuntu 26.04.1 LTS、16 核 CPU、30GB RAM、RTX 4060 Laptop（8GB VRAM / CUDA 13.5，双显卡需显式锁定独显）、Ubuntu 官方源 `Blender 5.0.1`、`FFmpeg 8.0.1`（`h264_nvenc`）、`Python 3.14.4`、`Node v26.15.0`。

---

## 一、核心设计决议摘要（Q1–Q11）

1. **渲染底座（Q1）**：Ubuntu 原生 Blender 5.x（EEVEE GPU + Geometry Nodes + Compositor + AgX）为核心；精细 2D HUD/文字作为透明高清图层合入 Blender 统一做光学后期；FFmpeg NVENC（BT.709）编码输出 MP4。
2. **编辑分工（Q2）**：Web 工作台为主控台 + 导出/打开 `.blend` 进 Blender 精修并支持保存后回 Web 一键渲染的逃生舱。
3. **布局与预览（Q3）**：Web 仅提供背景图垫底的轻量 2D 拖拽对齐布局框，绝不维护第二套前端特效引擎；所有真实画质通过按需触发 Blender 单帧快览（1–3 秒）或波形框选 5–8 秒带原声局部预览呈现。
4. **模板资产（Q4）**：建立标准 `.blend` 模板包规范，首期精做 2 套参考风格母版，后续直接用 Blender 微调或按规范改造社区现成 `.blend` 资产；砍掉 L3 AI 造特效模块工厂。
5. **AI Agent 职责（Q5）**：聚焦三件事——① 智能起手（元数据整理 + 模板/配色/默认参数 + 副歌试看区间）；② 可选自然语言调参（Pydantic 强校验防弱模型写坏工程）；③ 非强制 `notes.md` 宣发/封面灵感。无 LLM Key 时工作台 100% 纯手动可用。
6. **编排轻重与模型层（Q6）**：放弃通用 DAG 节点画布，采用业务专属轻量线性流水线 + 步骤进度与单步重跑面板；统一 OpenAI-Compatible 接口，支持 DeepSeek 等自定义提供商。
7. **音频识别（Q7）**：首期默认极速多频段 FFT + BPM/节拍 + 高潮段检测（2–5 秒/首）；数据结构预留 Demucs 四轨分离可选开关。
8. **首期组件自由度（Q8）**：母版基调 + 5 组可切换/可拖拽组件（背景、方/圆/隐藏封面、柱状/折线/径向/粒子频谱、HUD/艺术字文字层、辉光/漂浮粒子/色差光效）；`.lrc` 歌词留作二期可选组件。
9. **存储与演进（Q9）**：首期采用直观的「一曲一文件夹 + JSON」，但业务层统一走 **`ProjectStore` 仓储接口**；当后续视频作品增多时，实现 SQLite/数据库版 `ProjectStore` 并提供扫描既有曲目目录的一次性迁移脚本，业务层与前端零改动平滑升级。
10. **技术栈（Q10）**：Python 后端（FastAPI + `uv` + Pydantic + OpenAI SDK + `librosa`/`numpy`，子进程调度 Blender & FFmpeg）+ 轻量 Vite + React/TS 前端。
11. **启动策略（Q11）**：**画质先行**——先跑出一段 5 秒真实音频驱动的 Blender 参考风格预览 MP4 交由创作者肉眼确认无“AI 廉价感”，再铺开 Web 工作台与 AI Agent。

---

## 二、首期「一曲一文件夹」结构与数据库演进路径

首期本地目录布局（受 `.gitignore` 忽略，不入 Git）：

```text
projects/
  <project_id>/
    project.json            # 工程元数据、组件参数、归一化布局、步骤状态、逃生舱标记
    audio_features.json     # 多频段 FFT 帧矩阵、BPM、高潮推荐区间、元数据与封面主色
    inputs/
      audio.<ext>           # 原始 wav / mp3 / flac
      cover.<ext>           # 可选封面图
      background.<ext>      # 可选背景图
    scene.blend             # 由母版装配出的独立工程（支持 Blender 逃生舱手动精修）
    previews/               # 基于参数哈希缓存的单帧 PNG 与 5–8 秒局部预览 MP4
    frames/                 # 全片渲染 PNG 帧序列（天然支持断点续渲）
    notes.md                # AI 生成的非强制宣发/封面灵感笔记（可自由编辑/忽略）
    output.mp4              # 核心主产出（默认 1080p60 16:9 H.264 NVENC + 原曲音频）
```

**向数据库存储的平滑演进约束**：
- 所有读写 `project.json` 与曲目列表的逻辑严格收口在 `ProjectStore` 接口之后，并配备一套与实现解耦的**存储契约测试**；
- 后续接入 SQLite/数据库时，元数据、检索索引、参数历史与任务队列迁入数据库表，大文件（音视频、`.blend`、帧序列）继续留在 `projects/<project_id>/` 由路径字段索引，运行同一套 `ProjectStore` 契约测试即可保证零回归。

---

## 三、分阶段里程碑

### Milestone 1：画质先行验证（首要视觉门禁）
- [ ] 在本机 Ubuntu 26.04 安装配置 Blender 5.x，验证显式锁定 RTX 4060 GPU 执行 EEVEE 无头渲染与 FFmpeg NVENC（BT.709）编码链路。
- [ ] 编写极速音频特征提取脚本（`librosa`/`numpy` 多频段 FFT + BPM + 高潮段检测）。
- [ ] 制作首套对标参考图风格的 `.blend` 母版原型（含 Geometry Nodes 频谱、AgX 色彩管理、Compositor 光学辉光/色差及高清 2D 图层合成）。
- [ ] 用真实音乐片段渲染出 **5 秒真实音频驱动预览 MP4**，由创作者肉眼验收确认“专业画质达标、彻底告别 AI 廉价感”。

### Milestone 2：核心引擎、双模板规范与可演进后端
- [ ] 补齐 2 套对标参考图母版（赛博 HUD 风、插画氛围光效风）及 5 组统一可调组件契约。
- [ ] 实现 `ProjectStore` 仓储接口与文件系统 JSON 实现 + 完整存储契约测试。
- [ ] 实现 FastAPI 后端主链路（素材上传、音频分析、单帧/局部片段预览与缓存、逃生舱工程保护与重渲、帧序列断点续渲 + FFmpeg NVENC 全片输出、SSE/轮询进度与日志）。
- [ ] 跑通 FastAPI HTTP 接缝测试（Stub LLM + Fake Runner）与真实 Ubuntu/RTX 4060 GPU 冒烟测试。

### Milestone 3：轻量 Web 工作台与 Blender 逃生舱
- [ ] 搭建 Vite + React/TS 工作台：曲目列表、素材上传、模板与 5 组组件控制面板、步骤进度与单步重跑条。
- [ ] 实现轻量 2D 归一化拖拽布局画布（背景垫底 + 边界框拖拽/缩放/吸附对齐）与音频波形框选预览播放器。
- [ ] 打通 Blender 逃生舱 UI：一键打开/定位 `scene.blend`、识别手动保存状态、支持选择“基于手改工程渲染 MP4”或“按 Web 参数重新装配”。
- [ ] 补齐前端工作台核心交互行为测试。

### Milestone 4：轻量个人 AI Agent 工作流
- [ ] 实现统一 OpenAI-Compatible 配置与连通性测试（支持 DeepSeek 等自定义接口）。
- [ ] 实现 AI 智能起手（音频特征 + 封面主色 → 80 分默认模板/配色/高潮试看区间）。
- [ ] 实现侧边栏可选自然语言调参（Pydantic 强校验增量 Patch，弱模型异常拦截与可读提示）。
- [ ] 实现非强制宣发/封面灵感笔记生成与侧边自由编辑区，验证无 LLM Key 完整手动降级。

### Post-MVP 演进清单（按需开启）
- 切换到 SQLite / 数据库版 `ProjectStore`（附扫描既有 `projects/` 的一键迁移命令）
- 可选 Demucs AI 四轨分离音频增强开关
- `.lrc` 同步滚动歌词叠加组件
- 社区优质 `.blend` 模板包接入与整理
