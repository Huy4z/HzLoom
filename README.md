# HzLoom 2.0

面向个人 B 站音乐分享的 **Blender 5.x GPU 专业级音乐可视化工作台 + 轻量 AI Agent 工作流**。

核心主线：**导入本地原曲音频（WAV / MP3 / FLAC）与可选封面/背景图 → 极速音频特征分析 → Web 工作台选母版模板、2D 拖拽对齐布局、调 5 组视觉组件并看 Blender 按需局部真渲染预览（随时可开 `.blend` 逃生舱手动精修）→ 一键高容错断点续渲输出 1080p60 MP4**，辅以非强制、带强校验的自定义 OpenAI-Compatible AI 智能起手、自然语言调参与宣发灵感笔记。

---

## 核心特性

- **Blender 5.x 专业视觉底座**：基于 Blender 5.x EEVEE GPU + Geometry Nodes + Compositor + AgX 色彩管理与 2x 超采样 2D 高清 HUD 图层合成，显式锁定 NVIDIA 独显（拒绝回退 `llvmpipe` 等软渲染），由 FFmpeg NVENC 输出 BT.709 标准 1080p60 H.264 + AAC MP4。
- **双参考风格母版与标准化 `TemplatePack` v2.0**：
  - `cyber-hud`（[参考图](./docs/assets/ref-01-cyber-hud.jpg)）：赛博磨砂 HUD 面板、多层 HDR 波形频谱、外圈 3D 径向光环、竖向 Mini-EQ 与 AgX 光学后期。
  - `anime-ambient`（[参考图](./docs/assets/ref-02-anime-ambient.jpg)）：全出血插画氛围背景、中心光学能量球与轨道光弧、发光艺术字与左下镜像频谱柱。
  - 遵循 [Blender 母版模板规范](./docs/template-pack-spec.md) 的自定义或社区 `.blend` 母版放入 `templates/<template_id>/` 即可自动发现与渲染，无需修改调度代码。
- **5 组标准化可调视觉组件（`VisualComponents`）+ 2D 拖拽画布**：
  - 覆盖 **背景**（原图 / 模糊封面、模糊与低频呼吸缩放）、**封面框**（方形 / 圆形 / 隐藏、边框与光晕、缺省极简音乐图标回退）、**频谱**（柱状 / 折线 / 径向 / 粒子、HDR 主副色与灵敏度）、**曲目文字层**（HUD 信息卡 / 艺术字 / 隐藏、进度条与时间码）及 **光学氛围特效**（Bloom、3D 悬浮粒子、低频微震、镜头色散）。
  - Web 工作台提供 16:9 轻量 2D 拖拽对齐画布（含中心与安全边距吸附参考线），所有布局框采用分辨率无关的归一化坐标 `[0, 1]`。
- **按需局部真渲染预览（`TruePreview`）**：
  - 支持 1–3 秒单帧静态快览与在能量波形条上选定 5–8 秒区间生成带原声的局部动效短片；前端不维护第二套特效渲染引擎，确保所见即所得。
  - 基于 SHA-256 输入内容哈希自动缓存，参数未变时零耗时秒级命中。
- **高容错全片导出与断点续渲**：
  - 渲染输出至独立 PNG 帧序列，支持任务取消、单步重跑（音频分析 / AI 起手 / 预览 / 渲染 / 仅重编码）与输入指纹校验的断点续渲——中断后自动跳过已完整落盘的帧，参数或手改工程变化时自动失效旧帧。
- **Blender 逃生舱双向协作（`BlenderEscapeHatch`）**：
  - 随时一键导出单曲 `scene.blend` 并在本地 Blender GUI 中打开手动精修光照、材质、粒子或后期节点；保存后工作台自动检测自定义改动，支持基于手改工程直接局部预览与统一队列出片，或二次确认后重置回模板参数。
- **轻量可选 AI Agent（100% 可离线/纯手动运行）**：
  - 支持任意自定义 OpenAI-Compatible 接口（`base_url` / `model` / `api_key`），API Key 独立保存在 `0600` 权限的 `.hzloom/.llm_secret` 中且接口仅返回脱敏掩码。
  - 提供 **AI 智能起手**（结合曲目元信息与音频特征推荐模板、配色、视觉参数与试看片段）、**侧边栏自然语言调参**（结构化 JSON 经 Pydantic 严格白名单与数值越界校验，防弱模型改坏工程，支持变更 Diff 预览与一键撤销）以及非阻塞的 **宣发灵感笔记（`PublishingNotes` / `notes.md`）**。

---

## 环境要求

- **操作系统与 GPU**：Linux（已在 Ubuntu 26.04 + NVIDIA RTX 4060 实测验证；需正常工作的 NVIDIA 驱动、EGL/Vulkan ICD 与 NVENC 支持）
- **Blender**：Blender 5.x（安装于 `~/.local/bin/blender`、`PATH` 中，或通过 `HZLOOM_BLENDER_BIN` 指定）
- **FFmpeg**：系统 `ffmpeg` / `ffprobe`（建议支持 `h264_nvenc`）
- **Python**：Python `>= 3.12` 与 [`uv`](https://docs.astral.sh/uv/)
- **Node.js**：Node.js `>= 20` 与 `npm`（用于构建和运行 Web 工作台）

---

## 快速开始

### 1. 安装依赖

```bash
make setup
```

依赖来自 Python 与 npm 的锁文件。参考环境为 Python 3.14.4、Node 26.15.0、uv 0.14.0、npm 11.21.3。仍检查 Python 3.12 与 Node 20 的最低支持组合。需要安装带 libmp3lame 的 FFmpeg 和 ffprobe，普通检查用它们处理测试样例。

### 2. 启动工作台

```bash
make dev
```

默认使用工作台端口 5173、API 端口 8000。并行开发时，给新实例指定独立端口和目录。例如：

```bash
HZLOOM_API_PORT=18000 HZLOOM_WEB_PORT=15173 HZLOOM_DEV_DATA_DIR=.scratch/second-dev make dev
```

默认开发数据放在当前工作树的 `.scratch/dev`。端口被占用时启动会失败，并提示改端口。结束命令会关闭本次启动的进程。

### 3. 使用工作台

打开浏览器访问 `http://localhost:5173` 即可：
1. 新建曲目工程（`SongProject`）并上传原曲音频与可选封面/背景图；
2. 查看自动生成的音频特征与高潮能量时间轴，选用模板并在 2D 画布与组件面板微调布局与风格；
3. 按需点击单帧快览或 5–8 秒局部动效预览，需要更深度定制时点开 **Blender 逃生舱** 在本地 Blender 中精修；
4. 在流水线面板一键启动全片 1080p60 MP4 渲染与下载导出；
5. （可选）在右上角配置自定义 OpenAI-Compatible 模型，启用 AI 智能起手、侧边栏自然语言调参与宣发灵感笔记。

### 4. 命令行快速预览（CLI）

也可直接通过 CLI 对单首音频执行无头局部预览渲染：

```bash
uv run hzloom preview path/to/song.flac \
  --output-dir output/preview \
  --width 1920 --height 1080 --fps 60 --duration 5
```

---

## 环境变量配置

| 变量名 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `HZLOOM_BLENDER_BIN` | 自动探测 `~/.local/bin/blender` 或 `PATH` | 显式指定 Blender 5.x 可执行文件路径 |
| `HZLOOM_API_HOST` | `127.0.0.1` | FastAPI 服务监听地址 |
| `HZLOOM_API_PORT` | `8000` | FastAPI 服务监听端口 |
| `HZLOOM_PROJECTS_DIR` | `./projects` | 曲目工程（`SongProject`）文件系统存储根目录 |
| `HZLOOM_CONFIG_DIR` | `./.hzloom` | 本地 LLM 配置目录（`llm_config.json` 与 `0600` 权限 `.llm_secret`） |

---

## 项目结构

```text
HzLoom/
├── src/hzloom/                   # Python 后端、渲染驱动与 AI Agent
│   ├── api.py                    # FastAPI HTTP 路由与依赖注入入口
│   ├── cli.py                    # CLI 入口（gpu-check / preview）
│   ├── audio.py                  # 极速音频特征分析（FFT / 响度 / BPM / 高潮段 / 封面配色）
│   ├── blender_env.py            # Blender 5.x 探测与 NVIDIA 独显强校验
│   ├── blender_driver.py         # 通用 Blender 渲染驱动（5 组组件 / PNG 续渲 / 逃生舱兼容）
│   ├── blender_output.py         # Blender 全片异步输出适配和 GPU 诊断
│   ├── async_png.py              # 有界后台 PNG 编码与逐帧原子提交（默认关闭）
│   ├── template_registry.py      # TemplatePack v2.0 自动发现与清单校验
│   ├── visual_components.py      # 5 组 VisualComponents Pydantic 契约
│   ├── project_store.py          # ProjectStore 抽象与文件系统 JSON 仓储实现
│   ├── project_service.py        # 曲目工程生命周期、素材管理、AI 起手/调参与笔记服务
│   ├── preview_service.py        # TruePreview 服务（SHA-256 缓存、单帧 PNG / 5–8s MP4）
│   ├── render_service.py         # 全片渲染任务队列、指纹校验断点续渲、取消与单步重跑
│   ├── escape_hatch_service.py   # BlenderEscapeHatch 导出、本地打开、手改检测与重置
│   ├── llm_gateway.py            # OpenAI-Compatible 客户端协议与连通性校验
│   ├── llm_settings.py           # 密钥隔离的本地 LLM 配置存储
│   └── ai_agent.py               # AI 智能起手、自然语言强校验调参与 PublishingNotes 生成
├── web/                          # Vite + React + TypeScript Web 工作台
│   └── src/
│       ├── api/projects.ts       # 后端 REST API 客户端与类型定义
│       └── components/           # 2D 拖拽画布、5 组组件面板、预览/渲染/逃生舱/AI 侧边栏
├── templates/                    # 内置 Blender 母版模板包（TemplatePack v2.0）
│   ├── cyber-hud/                # 赛博 HUD 风参考母版
│   └── anime-ambient/            # 插画氛围光效风参考母版
├── tests/                        # 后端单元、HTTP 契约与真机 GPU 端到端测试
├── docs/                         # 模板规范、落地计划、视觉参考图与代理协作文档
└── GLOSSARY.md                   # HzLoom 2.0 领域术语表
```

---

## 核心 API 概览

启动后端后可通过 `http://127.0.0.1:8000/docs` 查看完整 OpenAPI 文档，主要端点分组如下：

- **模板与健康检查**：`GET /api/health`、`GET /api/templates`
- **曲目工程与音频分析**：`POST/GET /api/projects`、`GET/PATCH/DELETE /api/projects/{id}`、`POST /api/projects/{id}/assets`、`POST /api/projects/{id}/analyze`、`GET /api/projects/{id}/audio-features`
- **局部真渲染预览**：`POST /api/projects/{id}/preview/frame`、`POST /api/projects/{id}/preview/clip`、`GET /api/projects/{id}/previews/{filename}`
- **全片导出与步骤流水线**：`POST/GET /api/projects/{id}/render`、`POST /api/projects/{id}/render/cancel`、`POST /api/projects/{id}/steps/{step}/rerun`、`GET /api/projects/{id}/output/{filename}`
- **Blender 逃生舱**：`GET /api/projects/{id}/escape-hatch`、`POST /api/projects/{id}/escape-hatch/export`、`POST /api/projects/{id}/escape-hatch/open`、`POST /api/projects/{id}/escape-hatch/reassemble`
- **AI Agent 与宣发笔记**：`GET/PUT /api/llm/config`、`POST /api/llm/test`、`POST /api/projects/{id}/ai-kickstart`、`POST /api/projects/{id}/ai-tune`、`POST /api/projects/{id}/ai-tune/undo`、`GET/PUT /api/projects/{id}/notes`

---

## 开发与测试

- `make lint` 检查 Python 代码，`make format` 应用格式化。错误会给出具体文件和行号。
- `make check` 运行类型检查、普通后端测试、前端测试和构建。它不探测显卡。
- GPU 空闲且允许由这次验收占用时，运行 `HZLOOM_GPU_IDLE=1 make check-gpu`。它先验证 Blender 5.x 与 NVIDIA，再跑真实渲染和 NVENC 用例。关键用例被跳过视为失败。当前已有出片工作时，使用独立验收机器或等任务结束。
- 原有 `uv run hzloom gpu-check`、`uv run hzloom preview` 及手动启动命令仍可使用。手动启动后端为 `uv run python -m hzloom.api`，前端为 `npm --prefix web run dev`。
- 发布验收与回退演练：`uv run --locked python -m tools.release_acceptance.cli run --repo-root . --new-revision HEAD --previous-revision 0aef9fe --artifacts-dir .scratch/release-acceptance-51`。它会从提交构建干净发布包、在隔离 venv 安装启动并运行软件与真机 GPU 验收及回退演练；详见 [Spec #34 发布说明](./docs/releases/spec-34-release-notes.md) 与 [验收报告](./docs/releases/spec-34-release-verification.md)。

---

## 相关文档

- **正式规格书（GitHub Issue）**：[#10 HzLoom 2.0 Spec](https://github.com/Huy4z/HzLoom/issues/10)
- **Blender 母版模板规范**：[docs/template-pack-spec.md](./docs/template-pack-spec.md)
- **精简领域术语表**：[GLOSSARY.md](./GLOSSARY.md)
- **落地计划与里程碑**：[docs/plans/hzloom-v2-plan.md](./docs/plans/hzloom-v2-plan.md)
- **Spec #34 发布说明与回退手册**：[docs/releases/spec-34-release-notes.md](./docs/releases/spec-34-release-notes.md)
- **Spec #34 发布包验收与回退演练报告**：[docs/releases/spec-34-release-verification.md](./docs/releases/spec-34-release-verification.md)
- **议题追踪规范**：[docs/agents/issue-tracker.md](./docs/agents/issue-tracker.md)
- **历史归档（v0.1 废弃方案）**：[docs/archive/2026-12-22-initial-discovery/](./docs/archive/2026-12-22-initial-discovery/)
