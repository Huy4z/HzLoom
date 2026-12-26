# HzLoom Spec #34 发布说明与回退手册（Issue #51）

本文件记录 Spec #34 功能重构发布的验收范围、支持环境、兼容保证、回退步骤与提速策略边界。对应的真机验收原始指标见
[spec-34-release-acceptance.json](./spec-34-release-acceptance.json)，可读摘要见
[spec-34-release-verification.md](./spec-34-release-verification.md)。

- **已验证发布提交**：`fc9b8228d352b488ea0e75f914e5ad2dc50543a3`（`HEAD`，分支 `feat/spec-34-issue-51`）
- **上一可运行发布包基线**：`0aef9fee10a42b50ffd81e5aea9a60b3302db834`（`0aef9fe`，按本票要求锁定）
- **验收日期**：2026-12-26
- **验收结论**：**PASSED**（20 项发布验收检查 + 3 项回退演练检查全部通过；22 项 `make check` 软件检查和 4 项新增真机检查均为通过）

> 说明：验收时 `origin/main` 已推进至 `b11b9bb`，其中包含基础工具链提交与独立双页签修复，并已是本重构分支的祖先。
> 按 Issue #51 的任务约定，回退演练中的“上一可运行发布包”固定在 Spec #34 之前的 `0aef9fe` 构建，以保证与重构前旧主线的可比性。

## 1. 支持环境

以下为本机实际验收环境，也是本轮发布包的支持范围；最低版本要求来自仓库 `pyproject.toml`、`.python-version`、`.node-version` 与 README。

| 项目 | 已验证版本 / 配置 |
| :--- | :--- |
| 操作系统 | Linux `7.0.0-48-generic` x86_64（Ubuntu 26.04 实测） |
| Python / uv | Python `3.14.4`（最低 `>=3.12`）/ uv `0.14.0` |
| Node / npm / Web | Node `26.15.0`（最低 `>=20`）/ npm `11.21.3` / Vite + React 生产构建 `web-dist/` |
| Blender | `Blender 5.1.2`，EEVEE OpenGL，无头渲染 |
| FFmpeg / ffprobe | `ffmpeg 8.0.1-3ubuntu2`，`h264_nvenc`、`aac 320k 48kHz`、BT.709 |
| GPU / 驱动 | NVIDIA GeForce RTX 4060 Laptop GPU（8188 MiB），驱动 `620.73.04` |
| 渲染规格（验收集） | 640×360、24 fps、1.0 秒（24 帧）、640×360 单帧/片段；H.264 `yuv420p`、BT.709 `tv`、AAC 48 kHz 2 声道 |
| 旧浏览器/旧接口兼容 | 冻结 OpenAPI 契约（329f6f3 快照）、旧 CLI `gpu-check` / `preview`、旧两套模板包与 5 个旧工程样例 |

发布包目录结构（`release-manifest.json` 记录全部文件 SHA-256）：

```text
packages/new/
├── dist/hzloom-0.1.0-py3-none-any.whl
├── web-dist/                 # 前端生产构建产物
├── templates/                # cyber-hud、anime-ambient、minimal-studio 模板包
├── release-manifest.json
```

安装后运行 `python -m hzloom.api` 或 `hzloom` 时，工作目录需指向包含 `templates/` 的发布包根目录
（轮子不内嵌模板数据，保持现有模板目录发现与热替换方式）。数据目录通过 `HZLOOM_PROJECTS_DIR`、
`HZLOOM_CONFIG_DIR` 隔离，API 监听 `HZLOOM_API_HOST` / `HZLOOM_API_PORT`。

## 2. 发布阶段与验证门禁

### 2.1 软件检查门禁（干净克隆 / CI）

每次普通改动和发布前在仓库根目录运行：

```bash
make format && make lint && make check
```

本轮在 `/home/huy/workspace/hzloom-wt/issue-51` 实测结果：

- `ruff check src tests tools`：通过；`tools/development/quality.py`：通过（文件/函数长度、嵌套、分支、命名预算无新增违规）；`mypy`：122 个文件无问题。
- 后端非 GPU 测试：`253 passed, 1 skipped, 13 deselected`。
- 前端测试：`17` 个测试文件、`60` 个用例全部通过（含 `draftStore.test.ts` 与 `Draft/Tab` 恢复/冲突用例）。
- 前端构建：`tsc --noEmit && vite build` 成功。
- 冻结旧工程样例 `tests/fixtures/legacy/MANIFEST.json` 与 `tests/test_legacy_compatibility.py` 校验保持通过。

### 2.2 干净环境发布包构建、安装与启动门禁

发布包由 `tools/release_acceptance` 在隔离临时检出中从 Git 提交构建（不读取工作树源文件）：

```bash
uv run --locked python -m tools.release_acceptance.cli build-package \
  --repo-root . --revision <commit> --output-dir <staging>/packages/new \
  --logs-dir <staging>/logs --label new \
  --archive-path <staging>/archives/hzloom-new-<short>.tar.gz
```

门禁内容（全部 fail-closed，任一失败非零退出并阻止发布）：

1. 从目标提交导出干净源码快照，构建唯一 wheel（`uv build --wheel`）与前端生产包（`npm ci` + `npm run build`，新发布包同时运行 `npm test`）。
2. 复制模板包并校验 `cyber-hud`、`anime-ambient` 必需模板内容；生成 `release-manifest.json`（记录源码提交、工具版本、wheel 全部模块清单、所有文件 SHA-256 与大小）。
3. 在隔离目录创建全新 Python venv，仅安装 wheel（`uv pip install`，非 editable），用独立 staging 扫描脚本验证 `hzloom.__file__` 位于 venv `site-packages` 且不在源码树 `src/`、`tests/`、`tools/` 下。
4. 以发布包根目录为工作目录启动 `python -m hzloom.api`，验证 `/api/health`、`/api/templates`、`/openapi.json`；并用干净 venv Python 启动静态服务器验证 `web-dist/` 入口与静态资源可访问。
5. 保存所有构建/安装/启动/探测日志到产物目录，并在报告中记录路径与校验值。

### 2.3 真机 RTX 4060 GPU 验收门禁

在确认 `pgrep -ax blender` 与 `pgrep -ax ffmpeg` 无占用后执行真实渲染与编码（工具在 GPU 阶段前后再次检查空闲）。本轮覆盖：

| 验收项 | 实测结果 | 证据 |
| :--- | :--- | :--- |
| 清理旧工程读/写 | 5 个旧工程全部可读；归档筛选、素材下载、音频特征 30 帧、笔记读写、草稿改名保存、手改场景 409 保护与未确认重装配 400、中断帧 3 帧有效且只编码被拒 400 均通过 | `.scratch/release-acceptance-51/probes/legacy-model-*.json` 等 |
| 旧 HTTP 契约 | 旧 `old-http-openapi.json` 全部路径/方法/请求响应/组件约束兼容 | `frozen_legacy_http_contract` |
| 旧 CLI | 干净 venv `hzloom --help`、`hzloom gpu-check`、`hzloom preview` 实测通过 | `.scratch/release-acceptance-51/logs/cli-gpu-check.log`、`cli-preview.log` |
| `cyber-hud` 模板真机 | 24 帧完成；640×360@24fps、1.0s、H.264/AAC、BT.709/tv、`av_sync_delta=0.0s`、音画对齐偏移 `0.0ms`/相似度 `1.0`；保存首/中/尾关键帧 | `.scratch/release-acceptance-51/media/cyber-hud/`、`keyframes/cyber-hud/` |
| `anime-ambient` 模板真机 | 24 帧完成；媒体指标同规格；音画对齐偏移 `0.0ms`/相似度 `1.0`；保存首/中/尾关键帧 | `.scratch/release-acceptance-51/media/anime-ambient/`、`keyframes/anime-ambient/` |
| 手改场景（旧样例） | `legacy-manual-scene` 以 `custom_scene` 出片完成；首/中/尾关键帧与预览中绿色手改标记可见（中帧绿色像素占比 `0.520352`，中心绿色占优） | `.scratch/release-acceptance-51/media/manual-scene/`、`keyframes/manual-scene/` |
| 逃生舱 + Blender 5.1.2 分槽动作 | 新导出的 `scene.blend` 经真实 Blender 5.1.2 手改生成 `HZ_Acceptance_Slotted_MarkerAction`（1 个对象槽 `OBHZ_Acceptance_Slotted_Marker`、分层 strip、3 条 F-Curve）；自动检测手改并受保护（再次 export 返回 409 且文件哈希不变）；t=0.2/0.8 预览绿色标记质心从 `0.377` 移到 `0.6206`（位移 `0.2436`），证明动画生效 | `.scratch/release-acceptance-51/logs/blender-slotted-edit.log`、`keyframes/escape-hatch/` |
| 渲染队列与取消 | 任务运行中删除工程返回 409 `project_in_use`；取消后状态/阶段为 `cancelled`，保留 3 个有效 PNG 帧，确认子进程与占用释放 | `queue_cancel_resume_gpu` 指标 |
| 校验后续渲 | 续渲任务 `resumed=true`、`skipped_frames=3`（与中断前有效帧数一致）、补齐至 24 帧并发布完整 MP4；媒体指标与音画对齐通过 | `.scratch/release-acceptance-51/media/resume/` |
| 草稿恢复与冲突 | 旧 `edit_version` 过期保存返回 409 并返回最新工程（保留先保存值）；笔记 `notes_version` 过期返回 409 并保留已保存笔记；干净快照中前端 `npm test`（含每页签草稿持久化、刷新恢复与三选一切换）通过 | `.scratch/release-acceptance-51/logs/new-npm-test.log` |
| AI 未配置/关闭完整流程 | 干净配置目录 `configured=false`、`auto_kickstart=false`；`/ai-tune/propose` 与 `/ai-tune` 返回 `unconfigured` 且不写入；手动编辑名称/曲目/视觉组件/笔记后，AI 起手调用不覆盖手工数据；单帧预览与全片 MP4 正常完成，`edit_version`/`notes_version` 保持不变 | `.scratch/release-acceptance-51/media/ai-disabled/`、`keyframes/ai-disabled/` |
| 旧版本视觉对照 | `cyber-hud`、`anime-ambient`、手改场景在 t=0 的单帧与 `0aef9fe` 基线全帧及 `title`/`cover`/`spectrum` 区域平均差 `0.0/255`、显著差异像素 `0.000%`、最大差 `0.0/255`；单帧与同模板全片第 1 帧一致性同为 `0.0/255` | `probes/visual-parity-*.json`、`probes/preview-full-consistency-*.json` |
| 保留参考媒体 | `anime-short.mp4`、`cyber-short.mp4`、`hand-edited.mp4` 校验值未变且解码/规格/绿色手改标记通过 | `reference_media_compat` 指标与 `keyframes/reference_media/` |
| 原始样例完整性 | 验收全程只操作副本；结束复核 `tests/fixtures/legacy/MANIFEST.json` 所有文件哈希未变 | `source_fixtures_unchanged` |

**媒体规格实测共同结果**：所有产物 MP4 均为 640×360、24.0 fps、H.264 `yuv420p`、BT.709 `bt709/tv`、AAC 48 kHz 2 声道；
视频/音频/容器时长均为 `1.0s`、视频帧数 24、`ffprobe` 音视频时长差 `0.0s`，音频相关性对齐偏移 `0.0ms`
（CYBER/ANIME/手改场景相似度 `1.0`，合成音色/续渲/AI 关闭流程相似度 `0.99999`）。关键帧与最终 MP4 的路径、大小、
SHA-256 均记录在结构化报告 JSON 的 `artifacts` 分区（28 个关键帧、23 个媒体文件、37 个 GPU/CLI 产物、55 个日志、35 个探测结果）。

### 2.4 回退演练门禁（Release-Blocking）

回退演练在独立副本目录 `.scratch/release-acceptance-51/data/acceptance/rollback/projects` 上执行，步骤与实测结果：

1. 从 `0aef9fe` 构建并保存上一可运行发布包目录 `.scratch/release-acceptance-51/packages/previous` 与隔离归档
   `.scratch/release-acceptance-51/archives/hzloom-previous-0aef9fe.tar.gz`（SHA-256 `cb89713a7c78d333855c95bfdc17b733c4fa29de207472c0fcdd58586b584313`）。
2. 启动新发布包（`fc9b822`）干净环境服务，在旧工程副本上应用用户改动：
   - `legacy-analyzed`：名称、曲名/歌手/流派、频谱样式/主色、文字层标题、手写笔记；
   - `legacy-draft-minimal`：改名；
   - `legacy-archived`：改名并保持归档状态。
3. 在 `legacy-analyzed` 上启动真实全片渲染任务，验证运行中删除返回 409，并正常请求取消；等待任务确认到
   `status=cancelled, phase=cancelled`（已保留 1 个有效帧），确认 `blender`/`ffmpeg` 进程全部退出，再优雅停止新服务进程。
4. 恢复并启动上一发布包（`0aef9fe`）指向同一工程副本：健康检查通过，所有旧工程可列出/打开，旧接口可读取音频与特征、
   手改场景保护仍生效；逐项核对上述用户修改与 `notes.md` 内容全部保留。
5. 用旧发布包再保存一次工程名后重读，此前修改的曲名/歌手/流派、视觉组件与笔记仍全部保留。
6. 结论：**回退演练 PASSED**；任何步骤失败都会使工具抛出 `ReleaseAcceptanceError`、报告状态置为 `failed` 并以非零退出码阻止发布
   （已在 `tests/test_release_cli.py` 与 `tests/test_release_rollback_logic.py` 覆盖失败路径）。

> 兼容说明：`0aef9fe` 不认识后续新增的项目元数据字段（例如 `edit_version`、`notes_version`、发布产物记录等），旧版读取时会忽略并在重新保存时丢弃这些新字段；回退演练验证的是旧版支持的工程字段与 `notes.md` 用户内容完整保留。若未来升级会改变旧版可见字段格式，须先扩展本演练并重新验收。

## 3. 兼容性保证

- **旧工程读写**：`tests/fixtures/legacy/` 五个固定样例（缺省草稿、已分析、已归档、手改场景、中断导出）仅复制到临时目录测试，原件哈希锁定；旧接口可读素材/音频特征/笔记，草稿自动补默认值并保存，已归档默认隐藏且可通过 `include_archived=true` 找到。
- **旧 HTTP / CLI**：冻结的 329f6f3 OpenAPI 操作与组件约束保持兼容（允许新增端点/响应字段）；`hzloom gpu-check`、`hzloom preview` 参数与行为保留；旧媒体地址继续按工程已发布产物提供下载。
- **手改场景**：`escape_hatch` 仍拒绝静默覆盖已手改 `scene.blend`（409），未确认重装配 400；真实 Blender 5.1.2 手改（包括分槽 Action/Layer/Strip/F-Curve 动画）可被检测、保护并在单帧/全片渲染中使用。
- **两套旧模板**：`cyber-hud` 与 `anime-ambient` 母版、清单与渲染入口保留；第三套 `minimal-studio` 作为纯模板包共存；本轮不要求新增模板改动核心代码。
- **草稿恢复**：新工作台按页签/工程保存本地草稿，双页签编辑版本冲突返回 409 并带回最新工程与版本号，笔记独立版本；冲突保留两边草稿，不自动覆盖。
- **AI 关闭流程**：未配置 LLM、模型失败或返回非法内容时，创建/上传分析/手动编辑/笔记/单帧预览/全片导出仍完整可用，AI 建议不写入手改字段与已有笔记。
- **媒体交付门槛**：帧率误差 `<=0.1 fps`、帧数误差 `<=2` 帧、视频时长误差 `<=0.15s`、音视频轨道时长差 `<=0.12s`；BT.709、H.264 + AAC、取消/失败不破坏上一份已发布 MP4。
- **软件质量门禁**：`src/`、`tests/`、`templates/`、`tools/` 下新增/修改 Python 代码满足每文件 `<=600` 行、每函数 `<=60` 行、控制嵌套 `<=4`、分支 `<=12`、无泛化模块名；`mypy` 强制类型标注。

## 4. 回退操作步骤（生产/验收通用）

1. **提前保留上一可运行发布包**
   - 发布前用 `build-package` 从上一验收提交构建 package 与归档，并保存 `release-manifest.json`、wheel 与归档的 SHA-256：
     ```bash
     uv run --locked python -m tools.release_acceptance.cli build-package \
       --repo-root . --revision 0aef9fe \
       --output-dir .scratch/release-acceptance-51/packages/previous \
       --logs-dir .scratch/release-acceptance-51/logs --label previous \
       --archive-path .scratch/release-acceptance-51/archives/hzloom-previous-0aef9fe.tar.gz \
       --skip-frontend-tests
     uv run --locked python -m tools.release_acceptance.cli validate-package \
       --package-dir .scratch/release-acceptance-51/packages/previous
     ```
   - 把归档与 manifest 复制到独立于新版本的 staging 目录，记录 SHA-256；不要在验证后覆盖该归档。
2. **停止新队列并确认单写入方**
   - 对正在运行的新版本任务调用 `POST /api/projects/{project_id}/render/cancel?job_id=<job_id>`（或工作台取消），轮询
     `GET /api/projects/{project_id}/render` 直到 `status` 与 `phase` 均为 `cancelled`/终态。
   - 确认本次新服务启动的 Blender/FFmpeg 已退出：`pgrep -ax blender; pgrep -ax ffmpeg` 应无输出；确认项目占用已释放。
   - 优雅停止新 API 服务（例如向其进程组发送 SIGTERM 并等待退出）；不要在新旧服务同时写入同一工程目录。
3. **恢复并启动上一可运行发布包**
   - 解压保留归档或直接使用保留的 `packages/previous` 目录；用 `validate-package` 复核 manifest 全部文件 SHA-256。
   - 为其创建独立干净 venv 并安装 wheel（`uv venv` + `uv pip install <wheel>`），确保不使用 editable/源码安装；
     从发布包根目录（含 `templates/`）启动 `python -m hzloom.api`，把 `HZLOOM_PROJECTS_DIR`、`HZLOOM_CONFIG_DIR`
     指向原工程数据目录，设置独立 `HZLOOM_API_PORT`。
4. **验证旧版启动、读取与用户改动保留**
   - 等待 `/api/health` 返回 200；列出/打开旧工程，确认工程名、曲目信息、视觉组件、手写笔记可读。
   - 调用旧版 `PATCH /api/projects/{id}`（只改一个测试字段）后重读，确认此前全部用户改动与笔记仍保留。
   - 若任一项失败，停止操作并按备份恢复工程目录，不继续发布；保持失败状态与非零退出记录。
5. **重复演练命令**
   ```bash
   uv run --locked python -m tools.release_acceptance.cli run \
     --repo-root . --new-revision HEAD --previous-revision 0aef9fe \
     --artifacts-dir .scratch/release-acceptance-51 \
     --report-json docs/releases/spec-34-release-acceptance.json \
     --report-markdown docs/releases/spec-34-release-verification.md
   ```
   `--skip-gpu` 只运行软件验收（结果标记为 `software_only`，不作为发布门禁通过）；正式发布必须运行包含真机 GPU 与回退演练的完整命令。
   完整验收在 RTX 4060 空闲机器约需 2 分钟；产物目录 `.scratch/release-acceptance-51/` 被 `.gitignore` 忽略，不提交大 MP4、wheel 或 `.venv`。

## 5. 导出提速独立启用声明（Spec #34 / #49 / #50）

- 导出提速是**按路径独立评估、独立启用**的实验能力，默认策略与回退见
  [render-speedup-policy.md](../development/render-speedup-policy.md) 与代码 `src/hzloom/render_speedup_policy.py`。
- `#49` 在 RTX 4060 上的隔离实测结论为 **NO-GO**：PNG 压缩档 `10/5/0` 在 Blender 5.1.2 均坍缩为 zlib level 0，端到端虽快约 14%，但峰值帧磁盘占用达 `3.1788x`（超 `<=1.50x` 门槛）；批次 `animation=True` 在现代码下仅快 `1.88%` 且触发画面一致性/续渲回归。报告见
  [png-compression-benchmark.md](../research/png-compression-benchmark.md)。
- `#50` 因此保持全部路径（`workbench_1080p60`、`workbench_4k`、`custom_scene`、`workbench_other`）默认旧配置：
  `png_compression = 15` 与逐帧 `bpy.ops.render.render(write_still=True)`；仅当某路径提供匹配该路径的完整资格证据时才可独立切换为 `verified_enabled`，且不得扩散到未验证路径。
- **本次功能发布不等待提速实验成功**：即使提速实验不通过（当前 NO-GO），功能版本仍按本说明验收发布；回退到旧配置/旧执行入口时，已有成片持续可下载，有效 PNG 帧可跨压缩档无损续渲与只编码。旧 CLI 入口 `hzloom gpu-check` 与 `hzloom preview` 保持旧默认值。

## 6. 发布产物与校验值摘要

完整文件清单、全部关键帧/媒体/日志/探测文件路径与 SHA-256 见
[spec-34-release-acceptance.json](./spec-34-release-acceptance.json)。核心包校验值：

| 产物 | 路径（相对仓库根） | SHA-256 | 大小 |
| :--- | :--- | :--- | ---: |
| 新发布 manifest | `.scratch/release-acceptance-51/packages/new/release-manifest.json` | `84230a5ab7bf5b0ab2c91eb78d9b27186ef50114e798867795c155742c6e908b` | 6171 B |
| 新发布 wheel | `.scratch/release-acceptance-51/packages/new/dist/hzloom-0.1.0-py3-none-any.whl` | `8b2a66118b009a640abc79bf04be537c96644805de6a58580e7da374ee114468` | 216272 B |
| 新发布归档 | `.scratch/release-acceptance-51/archives/hzloom-new-fc9b822.tar.gz` | `fd09513ea2b14f85583054895f0938fb7044aec34ece4b50c7293be02f2ce737` | 723475 B |
| 上一发布 manifest | `.scratch/release-acceptance-51/packages/previous/release-manifest.json` | `3ade8f5ddb10199daeb075d5dfbd5e6d60b85482f067460114608a246d27dce0` | 3807 B |
| 上一发布 wheel | `.scratch/release-acceptance-51/packages/previous/dist/hzloom-0.1.0-py3-none-any.whl` | `b39190ddb5ff8afeb599cdcf6bf4b96e4628c6092aec9a049c49da9da7825359` | 115908 B |
| 上一发布归档（隔离保留） | `.scratch/release-acceptance-51/archives/hzloom-previous-0aef9fe.tar.gz` | `cb89713a7c78d333855c95bfdc17b733c4fa29de207472c0fcdd58586b584313` | 507972 B |

> 上述 `.scratch/` 产物目录不被提交；`release-manifest.json` 中记录 wheel/web-dist/templates 每个文件的校验值，
> 本报告 JSON 的 `artifacts` 分区记录 28 个提取关键帧、5 个成片 MP4、37 个 CLI/GPU 产物、55 个日志与 35 个探测 JSON 的路径、
> 大小与 SHA-256，可按同一命令在任意干净机器复现。
