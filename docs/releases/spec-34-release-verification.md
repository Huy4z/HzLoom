# Spec #34 发布包验收与回退演练报告（Issue #51）

- **结论**：`Status: PASSED`（21 项验收检查 + 3 项回退演练检查全部通过）
- **已验证发布代码提交**：`a529d2c389d6dc5b773a76f8f505fdc03c1bfac1`（`a529d2c`，验收时 `feat/spec-34-integration` HEAD；随后仅追加本报告与发布说明的文档更新提交，不再改动代码）
- **上一可运行发布包基线**：`b11b9bb6244c40f5155772893401da6673fa2c1d`（`b11b9bb`，`origin/main`，含 #35–#38 工具链/旧样例/双页签 `edit_version` 与 `notes_version` 保护）
- **验收时间**：2026-12-26（UTC `2026-12-26T08:19:28Z`）
- **结构化指标/校验值**：[spec-34-release-acceptance.json](./spec-34-release-acceptance.json)
- **发布说明与回退手册**：[spec-34-release-notes.md](./spec-34-release-notes.md)
- **产物根目录（gitignored）**：`.scratch/release-acceptance-51`

## 1. 执行命令

```bash
# 仓库质量门禁（在发布代码提交 a529d2c 上通过）
make format && make lint && make check

# 干净环境发布包构建 + 软件/真机 GPU 验收 + b11b9bb 回退演练（通过）
# 注意：生成的报告写入 .scratch/，不覆盖本叙事报告
uv run --locked python -m tools.release_acceptance.cli run \
  --repo-root . --new-revision HEAD --previous-revision b11b9bb \
  --artifacts-dir .scratch/release-acceptance-51 \
  --report-json .scratch/release-acceptance-51/generated-report.json \
  --report-markdown .scratch/release-acceptance-51/generated-report.md

# 针对性真机 GPU 回归测试（通过）
uv run --locked python -m pytest -q -s -m gpu \
  tests/test_visual_baseline_gpu.py tests/test_templates_gpu.py \
  tests/test_third_template_gpu.py tests/test_escape_hatch_gpu.py \
  tests/test_full_render_gpu.py tests/test_pipeline_smoke.py
```

验收工具改动：`--skip-frontend-tests` 已移除（发布构建/验收始终运行 `npm test`）；`--skip-gpu` 为仅软件检查模式并返回退出码 `2`，绝不作为发布门禁通过；
`--revision WORKTREE` 被拒绝；`run` 重跑时保留 `packages/previous` 与 `archives/`；报告禁止覆盖 `docs/` 下文件（除非显式隐藏开关）。

## 2. 环境与发布包

| 项目 | 实测值 |
| :--- | :--- |
| 系统 / 架构 | Linux `7.0.0-48-generic` x86_64（glibc 2.43） |
| Python / uv | Python `3.14.4` / uv `0.14.0` |
| Node / npm | Node `26.15.0` / npm `11.21.3` |
| Blender | `5.1.2`（OpenGL，无头 EEVEE） |
| FFmpeg / ffprobe | `8.0.1-3ubuntu2`（`h264_nvenc`） |
| GPU / 驱动 | NVIDIA GeForce RTX 4060 Laptop GPU（8188 MiB）/ `620.73.04`（运行期动态探测并记录，不再硬编码型号） |
| 干净环境导入来源 | `.scratch/release-acceptance-51/clean-env/new/lib/python3.14/site-packages/hzloom/__init__.py`（版本 `0.1.0`，零源码树导入） |

| 发布包产物 | 路径 | SHA-256 | 大小 |
| :--- | :--- | :--- | ---: |
| 新发布 manifest | `.scratch/release-acceptance-51/packages/new/release-manifest.json` | `67ce8efff25ee2c7bf9a1e3a25d65380e7469bd1ee998c016f1c3170fa40a6ad` | 6409 B |
| 新发布 wheel | `.scratch/release-acceptance-51/packages/new/dist/hzloom-0.1.0-py3-none-any.whl` | `fb3654c47d5e8d1a3b2da284022d4254f053092b58a22e0d6523bb52b3a1388d` | 231471 B |
| 新发布归档 | `.scratch/release-acceptance-51/archives/hzloom-new-a529d2c.tar.gz` | `d9baf2f24c7bf93a47ad14c6852e1c34e4b24eaa75dd5ac3933ca247afdf40d9` | 738733 B |
| 上一发布 manifest | `.scratch/release-acceptance-51/packages/previous/release-manifest.json` | `4b8541ab46448b0f4fcb74a6d4030053d06c8c7198e6f66d4b9abc5cbe72d91f` | 4027 B |
| 上一发布 wheel | `.scratch/release-acceptance-51/packages/previous/dist/hzloom-0.1.0-py3-none-any.whl` | `cdcc28917b96d889481dbbc21ddade0963b75aecd9174634efdbb3875cd0c5fc` | 118904 B |
| 上一发布归档（隔离保留） | `.scratch/release-acceptance-51/archives/hzloom-previous-b11b9bb.tar.gz` | `21406ca6dd38453c9fc3879a921568661efe6951c99caed2d8e92ff23c7e9cbd` | 512377 B |

## 3. 软件与真机 GPU 验收结果（21/21 通过）

| 检查项 | 状态 | 耗时 (s) | 关键结果 |
| :--- | :---: | ---: | :--- |
| `prepare_isolated_inputs` | passed | 0.012 | 5 个旧工程与参考媒体复制到隔离目录，原件未改动 |
| `launch_clean_release_server` | passed | 1.339 | 干净 venv 从发布包启动 API，健康检查就绪 |
| `repo_quality_gate` | passed | 64.365 | `ruff`、`quality.py` 预算、`mypy`（147 源文件）与后端非 GPU pytest（`379 passed, 1 skipped, 13 deselected`）全部通过并留存日志 |
| `clean_import_and_launch` | passed | 0.456 | `hzloom` 从 venv `site-packages` 导入；3 套模板可用；36 个 OpenAPI 路径；CLI help 正常 |
| `frozen_legacy_http_contract` | passed | 0.003 | 冻结 329f6f3 OpenAPI（31 操作、51 schema，含 `properties` 中名为 `title`/`description` 的字段）结构兼容 |
| `frontend_dist_launch` | passed | 0.107 | 干净 venv 静态服务返回 `web-dist/index.html` 及全部资源 200 |
| `legacy_project_read_write` | passed | 0.398 | 5 旧工程读取/素材/特征 30 帧/笔记/写入持久化/手改保护/中断帧只编码拒绝 400 全部通过 |
| `draft_recovery` | passed | 0.021 | 过期 `edit_version` 与 `notes_version` 均返回 409 并保留已保存值；干净快照前端 `npm test`（18 文件 72 用例）通过 |
| `reference_media_compat` | passed | 2.200 | 3 份保留 MP4 哈希/规格/解码通过；手改视频绿色标记中心占比 51.25% |
| `gpu_cli_probe` | passed | 1.274 | Blender 5.1.2 + 动态探测 NVIDIA GPU，无软渲染回退 |
| `template_cyber_hud_gpu` | passed | 8.814 | 24 帧完成；640×360@24fps、1.0s、H.264/AAC、BT.709/tv；音画差 `0.0s`，对齐偏移 `0.0ms`/相似度 `1.0` |
| `template_anime_ambient_gpu` | passed | 7.873 | 同上；24 帧完成，媒体与音画同步指标一致 |
| `previous_release_baseline_previews` | passed | 5.299 | `b11b9bb` 干净环境启动并渲染 3 份基线帧（cyber-hud/anime-ambient/manual-scene） |
| `legacy_manual_scene_custom_gpu` | passed | 10.460 | 旧手改场景出片 24 帧完成；中帧绿色手改像素占比 `0.520352`，中心绿色占优；旧工程 `legacy-art/` 绑定资源兼容 |
| `escape_hatch_slotted_action_gpu` | passed | 7.542 | 真实 Blender 5.1.2 手改生成 1 个分槽 Action（1 slot、layered、3 F-Curve）；导出保护 409；t=0.2→0.8 标记质心位移 `0.2436` |
| `visual_parity_previous_release` | passed | 1.257 | `cyber-hud` / `anime-ambient` / `manual-scene` 与 `b11b9bb` 基线全帧及 `title`/`cover`/`spectrum` 区域每通道平均差 `0.0/255`、显著差异 `0.000%`；单帧与全片第 1 帧一致性同为 `0.0/255` |
| `queue_cancel_resume_gpu` | passed | 18.866 | 运行中删除 409；取消终态 `cancelled` 保留 3 有效帧；续渲 `resumed=true, skipped_frames=3/24` 补齐并发布完整 MP4；随后再次取消未破坏已发布 MP4（前后 SHA-256 均为 `65379fe1...`）；对齐 `0.0ms`/相似度 `0.99999` |
| `ai_disabled_full_flow_gpu` | passed | 9.790 | 未配置 LLM，`ai-tune/propose` 与 `ai-tune` 均 `unconfigured` 不写入；手动编辑/笔记保留并完成预览与 24 帧 MP4 |
| `legacy_cli_preview_gpu` | passed | 10.771 | 干净 venv `hzloom preview` 产出 PNG + MP4，媒体与音画对齐通过 |
| `source_fixtures_unchanged` | passed | 0.004 | 旧工程 fixture MANIFEST 哈希保持不变 |
| `acceptance_server_shutdown` | passed | 0.000 | 验收服务进程正常退出 |

仓库质量门禁本身（`make format && make lint && make check`，代码提交 `a529d2c`）：
`ruff` 与 `quality.py` 通过；`mypy` 147 源文件无问题；后端 `379 passed, 1 skipped, 13 deselected`；
前端 18 个测试文件 / 72 用例全部通过；`tsc --noEmit && vite build` 成功；冻结旧工程样例校验通过。

**媒体规格实测共同结果**：所有产物 MP4 均为 640×360、24.0 fps、H.264 `yuv420p`、BT.709 `bt709/tv`、AAC 48 kHz 2 声道；
视频/音频/容器时长均为 `1.0s`、视频帧数 24、`ffprobe` 音视频时长差 `0.0s`，音频相关性对齐偏移 `0.0ms`
（CYBER/ANIME/手改场景/CLI 预览相似度 `1.0`，续渲/AI 关闭流程相似度 `0.99999`）。关键帧与最终 MP4 的路径、大小、
SHA-256 均记录在结构化报告 JSON 的 `artifacts` 分区（28 个关键帧、24 个媒体文件、37 个 GPU/CLI 产物、56 个日志、35 个探测结果）。

### 3.1 模板关键帧与成片校验值

| 验收项 | 成片 / 关键帧 | 路径 | SHA-256 |
| :--- | :--- | :--- | :--- |
| cyber-hud | final.mp4（366960 B） | `.scratch/release-acceptance-51/media/cyber-hud/final.mp4` | `bd372e136aa0849d08df1f75441c811b0ad9fa727435f40eb0feb202e29a2467` |
| cyber-hud | start (0.1s) | `.scratch/release-acceptance-51/keyframes/cyber-hud/start.png` | `617ae654f0aa8d5366130557d81580010b1b1398f2a84aa1d85d0f73023bef6a` |
| cyber-hud | mid (0.5s) | `.scratch/release-acceptance-51/keyframes/cyber-hud/mid.png` | `965b3e2df9c09ddd8abb299c2a0fef4c02f36b8b1ecf88944d4753981f1eb0c0` |
| cyber-hud | end (0.9s) | `.scratch/release-acceptance-51/keyframes/cyber-hud/end.png` | `d0087737c6575702fa01c525b2fa3ca80f1d76ae07e2d27e693394d6f5860ac4` |
| anime-ambient | final.mp4（290642 B） | `.scratch/release-acceptance-51/media/anime-ambient/final.mp4` | `f394121a1a37a9149050218a3be169e2f38d81d36401f1e6805541c36f1d2e97` |
| anime-ambient | start (0.1s) | `.scratch/release-acceptance-51/keyframes/anime-ambient/start.png` | `430792ebabffaa99f0ade33fbb9b79b5db80bf76e4b18aefa2a697c8176ce121` |
| anime-ambient | mid (0.5s) | `.scratch/release-acceptance-51/keyframes/anime-ambient/mid.png` | `9974bd1efc28d31cf70066081e605c0a9305750cb7cba2e84b594a952d52ca4a` |
| anime-ambient | end (0.9s) | `.scratch/release-acceptance-51/keyframes/anime-ambient/end.png` | `c84f9be3b45ce9f3862fd75615f9a8017ffba87176417dc430aead3b5b35846e` |
| 手改场景 | final.mp4（273181 B） | `.scratch/release-acceptance-51/media/manual-scene/final.mp4` | `491ea908d79a17d0d6139209a448de65e235b2bad30e33bfa0ad014b68bc10b9` |
| 手改场景 | mid (0.5s) 绿色标记 | `.scratch/release-acceptance-51/keyframes/manual-scene/mid.png` | `9cc0919c42047fc7007b052842aa0086ca73d044fb4c9322ff64c10c13b59f23` |
| 续渲 | final.mp4（308208 B） | `.scratch/release-acceptance-51/media/resume/final.mp4` | `65379fe1e04c67e1de3fd440f35e5e97e5b020f9a491955cb09831fddfd50e31` |
| 续渲 | mid (0.5s) | `.scratch/release-acceptance-51/keyframes/resume/mid.png` | `0ec7f0efebb084fb7fb9f74b7cf563d5cd63a215a61c96f1afe5724e959aa3fc` |
| AI 关闭流程 | final.mp4（298811 B） | `.scratch/release-acceptance-51/media/ai-disabled/final.mp4` | `14e17aba7abd2cda7d2b3af112d3265a0bee4a05484597a79b2346cd25db4797` |
| AI 关闭流程 | mid (0.5s) | `.scratch/release-acceptance-51/keyframes/ai-disabled/mid.png` | `f4fc0fa45bef491776f21d4a4aff6324096def26d53a95bff3d65a0975adaf5b` |
| CLI 预览 | preview.mp4（266424 B） | `.scratch/release-acceptance-51/gpu/cli-preview/preview.mp4` | `2df38ad7a0b95adfd38f83f7c45492b0026b93d4ceb226e12bc5f8d6abf69f1f` |
| 逃生舱分槽动作 | 手改后 scene.blend | `.scratch/release-acceptance-51/data/acceptance/projects/legacy-analyzed/scene.blend` | `a933aa3c61e34f510a957b6594ed28ee7970296611227a531abd3e0207b79bff` |

其余关键帧（三套模板/手改/续渲/AI 关闭/CLI 预览的 start/mid/end、逃生舱 t=0.2/0.8 预览、旧版基线帧与参考媒体帧）
以及全部 56 个日志、35 个探测 JSON、37 个 CLI/GPU 中间产物的路径、大小与 SHA-256 均在
[spec-34-release-acceptance.json](./spec-34-release-acceptance.json) 的 `artifacts` 分区记录。

## 4. 回退演练结果（3/3 通过，release-blocking）

回退演练在独立副本目录 `.scratch/release-acceptance-51/data/acceptance/rollback/` 上执行，步骤与实测结果：

| 步骤 | 结果 |
| :--- | :--- |
| 1. 隔离保存上一发布包 | 从 `b11b9bb` 构建并校验上一发布包；归档 `.scratch/release-acceptance-51/archives/hzloom-previous-b11b9bb.tar.gz`（SHA-256 `21406ca6...`）在多次重跑间保留 |
| 2. 新版本应用用户改动 | 在 3 个旧工程副本上应用名称、曲名/歌手/流派、频谱样式/主色、文字标题与手写笔记；`legacy-analyzed` 记录 `edit_version=2, notes_version=2`，`legacy-draft-minimal` 为 `2/1`，`legacy-archived` 为 `2/1` |
| 3. 启动任务并干净停止新队列 | 新版本全片任务运行中删除返回 409；取消终态 `status=cancelled, phase=cancelled`，保留 1 个有效帧；Blender/FFmpeg 进程全部退出；新服务正常停止 |
| 4. 旧版恢复、读取与改动保留 | `b11b9bb` 服务健康启动，读取全部旧工程/素材/特征/手改保护；全部编辑值与 `notes.md` 内容保留；`edit_version`/`notes_version` 保持为 `2/2`、`2/1`、`2/1` |
| 5. 旧版再保存并重读 | 用 `b11b9bb` PATCH 改名并保存笔记后，`legacy-analyzed` 的 `edit_version`/`notes_version` 递增为 `3/3`，此前全部用户字段与笔记仍保留，未发生新字段丢失或版本回退 |
| 6. 总判定 | **PASSED**；任一编辑/版本丢失、读取失败或进程未退出都会导致非零退出与报告 `status=failed`，阻止发布 |

> `b11b9bb` 已包含 #35–#38 的 `edit_version` 与 `notes_version` 双版本保护，但早于本分支新增的
> `published_previews` / `published_outputs` 元数据字段；演练验证的是 `b11b9bb` 支持的全部用户可见字段、
> `edit_version`/`notes_version` 与笔记内容在回退及旧版再保存后完整保留。

## 5. 备注

- 本轮按 Ticket #51 使用实际上一可运行发布基线 `b11b9bb`（`origin/main`，含 #35–#38），并在修复后的发布代码提交 `a529d2c` 上完成干净环境安装、启动、软件与真机检查。
- 代码审查修复后，导出提速维持按路径独立开关：当前全部路径默认 `png_compression=15` 与逐帧 `write_still=True`；`#49` 为 NO-GO，
  `adoption_gate.py` 已强制执行全部时间/波动/磁盘/画质/音画同步/生命周期门槛，仓库提交的基准数据评估为 `retain_baseline`（未通过采用门槛），详见
  [render-speedup-policy.md](../development/render-speedup-policy.md) 与 [png-compression-benchmark.md](../research/png-compression-benchmark.md)。
- 本轮发布修复了代码审查发现的 AI 写入保护、路径/符号链接隔离、占用互斥、手改场景保护、预览取消、续渲与出处记录、模板契约、前端隔离、发布工具 fail-closed 与采用门槛等问题；
  对应回归测试已纳入 `make check` 与验收的 `repo_quality_gate`。
