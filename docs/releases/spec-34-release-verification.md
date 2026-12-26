# Spec #34 发布包验收与回退演练报告（Issue #51）

- **结论**：`Status: PASSED`
- **已验证提交**：`fc9b8228d352b488ea0e75f914e5ad2dc50543a3`（`feat/spec-34-issue-51`，`HEAD`）
- **上一可运行发布包基线**：`0aef9fee10a42b50ffd81e5aea9a60b3302db834`（`0aef9fe`）
- **验收时间**：2026-12-26（UTC `2026-12-26T07:33:10Z`）
- **结构化指标/校验值**：[spec-34-release-acceptance.json](./spec-34-release-acceptance.json)
- **发布说明与回退手册**：[spec-34-release-notes.md](./spec-34-release-notes.md)
- **产物根目录（gitignored）**：`.scratch/release-acceptance-51`

## 1. 执行命令

```bash
# 仓库质量门禁（已通过）
make format && make lint && make check

# 干净环境发布包构建 + 软件/真机 GPU 验收 + 回退演练（已通过）
uv run --locked python -m tools.release_acceptance.cli run \
  --repo-root . --new-revision HEAD --previous-revision 0aef9fe \
  --artifacts-dir .scratch/release-acceptance-51 \
  --report-json docs/releases/spec-34-release-acceptance.json \
  --report-markdown docs/releases/spec-34-release-verification.md

# 针对性真机 GPU 回归测试（已通过）
uv run --locked python -m pytest -q -s -m gpu \
  tests/test_visual_baseline_gpu.py tests/test_templates_gpu.py \
  tests/test_third_template_gpu.py tests/test_escape_hatch_gpu.py \
  tests/test_full_render_gpu.py tests/test_pipeline_smoke.py
```

## 2. 环境与发布包

| 项目 | 实测值 |
| :--- | :--- |
| 系统 / 架构 | Linux `7.0.0-48-generic` x86_64（glibc 2.43） |
| Python / uv | Python `3.14.4` / uv `0.14.0` |
| Node / npm | Node `26.15.0` / npm `11.21.3` |
| Blender | `5.1.2`（OpenGL，无头 EEVEE） |
| FFmpeg / ffprobe | `8.0.1-3ubuntu2`（`h264_nvenc`） |
| GPU / 驱动 | NVIDIA GeForce RTX 4060 Laptop GPU（8188 MiB）/ `620.73.04` |
| 干净环境导入来源 | `.scratch/release-acceptance-51/clean-env/new/lib/python3.14/site-packages/hzloom/__init__.py`（版本 `0.1.0`，零源码树导入） |

| 发布包产物 | 路径 | SHA-256 | 大小 |
| :--- | :--- | :--- | ---: |
| 新发布 manifest | `.scratch/release-acceptance-51/packages/new/release-manifest.json` | `84230a5ab7bf5b0ab2c91eb78d9b27186ef50114e798867795c155742c6e908b` | 6171 B |
| 新发布 wheel | `.scratch/release-acceptance-51/packages/new/dist/hzloom-0.1.0-py3-none-any.whl` | `8b2a66118b009a640abc79bf04be537c96644805de6a58580e7da374ee114468` | 216272 B |
| 新发布归档 | `.scratch/release-acceptance-51/archives/hzloom-new-fc9b822.tar.gz` | `fd09513ea2b14f85583054895f0938fb7044aec34ece4b50c7293be02f2ce737` | 723475 B |
| 上一发布 manifest | `.scratch/release-acceptance-51/packages/previous/release-manifest.json` | `3ade8f5ddb10199daeb075d5dfbd5e6d60b85482f067460114608a246d27dce0` | 3807 B |
| 上一发布 wheel | `.scratch/release-acceptance-51/packages/previous/dist/hzloom-0.1.0-py3-none-any.whl` | `b39190ddb5ff8afeb599cdcf6bf4b96e4628c6092aec9a049c49da9da7825359` | 115908 B |
| 上一发布归档（隔离保留） | `.scratch/release-acceptance-51/archives/hzloom-previous-0aef9fe.tar.gz` | `cb89713a7c78d333855c95bfdc17b733c4fa29de207472c0fcdd58586b584313` | 507972 B |

## 3. 软件与真机 GPU 验收结果（20/20 通过）

| 检查项 | 状态 | 耗时 (s) | 关键结果 |
| :--- | :---: | ---: | :--- |
| `make lint` / `mypy` / CPU pytest / web test / web build | PASS | — | `ruff` 与质量预算通过；`mypy` 122 文件无问题；`253 passed, 1 skipped, 13 deselected`；前端 17 文件 60 用例通过并完成 Vite 构建 |
| `prepare_isolated_inputs` | passed | 0.013 | 旧工程与参考媒体复制到隔离目录，原件未改动 |
| `launch_clean_release_server` | passed | 1.238 | 干净 venv 从发布包启动 API，健康检查就绪 |
| `clean_import_and_launch` | passed | 0.459 | `hzloom` 从 venv `site-packages` 导入；模板列表含新包全部模板；CLI help 正常 |
| `frozen_legacy_http_contract` | passed | 0.003 | 冻结 329f6f3 OpenAPI 契约兼容 |
| `frontend_dist_launch` | passed | 0.107 | 干净 venv 静态服务返回 `web-dist/index.html` 及全部资源 200 |
| `legacy_project_read_write` | passed | 0.406 | 5 旧工程读取/素材/特征/笔记/归档筛选/写入持久化/手改保护/中断帧只编码拒绝 400 全部通过 |
| `draft_recovery` | passed | 0.021 | 过期编辑版本与笔记版本均返回 409 并保留已保存值；干净快照前端草稿测试通过 |
| `reference_media_compat` | passed | 1.838 | 3 份保留 MP4 哈希/规格/解码通过；手改视频绿色标记中心占比 51.25% |
| `gpu_cli_probe` | passed | 1.146 | Blender 5.1.2 + NVIDIA RTX 4060，无软渲染回退 |
| `template_cyber_hud_gpu` | passed | 8.089 | 24 帧完成；640×360@24fps，1.0s，H.264/AAC，BT.709/tv，音画差 `0.0s`，对齐偏移 `0.0ms`/相似度 `1.0` |
| `template_anime_ambient_gpu` | passed | 7.426 | 同上；24 帧完成，媒体与音画同步指标一致 |
| `previous_release_baseline_previews` | passed | 5.214 | 0aef9fe 干净环境启动并渲染 3 份基线帧 |
| `legacy_manual_scene_custom_gpu` | passed | 10.060 | 旧手改场景出片 24 帧完成；中帧绿色手改像素占比 `0.520352`，中心绿色占优 |
| `escape_hatch_slotted_action_gpu` | passed | 7.513 | 真实 Blender 5.1.2 手改生成 1 个分槽 Action（1 slot、layered、3 F-Curve）；导出保护 409；t=0.2→0.8 标记质心位移 `0.2436` |
| `visual_parity_previous_release` | passed | 1.189 | `cyber-hud` / `anime-ambient` / `manual-scene` 与 0aef9fe 基线全帧及 `title`/`cover`/`spectrum` 区域平均差 `0.0/255`、显著差异 `0.000%`；单帧与全片第 1 帧一致性同为 `0.0/255` |
| `queue_cancel_resume_gpu` | passed | 15.807 | 运行中删除 409；取消终态 `cancelled` 保留 3 有效帧；续渲 `resumed=true, skipped_frames=3/24` 补齐并发布完整 MP4；对齐 `0.0ms`/相似度 `0.99999` |
| `ai_disabled_full_flow_gpu` | passed | 9.367 | 未配置 LLM，`ai-tune/propose` 与 `ai-tune` 均 `unconfigured` 不写入；手动编辑/笔记保留并完成预览与 24 帧 MP4 |
| `legacy_cli_preview_gpu` | passed | 10.826 | 干净 venv `hzloom preview` 产出 PNG + MP4，媒体与音画对齐通过 |
| `source_fixtures_unchanged` | passed | 0.004 | 旧工程 fixture MANIFEST 哈希保持不变 |
| `acceptance_server_shutdown` | passed | 0.000 | 验收服务进程正常退出 |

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
| 逃生舱分槽动作 | 手改后 scene.blend | `.scratch/release-acceptance-51/data/acceptance/projects/legacy-analyzed/scene.blend` | `baa75abdae0af7b938e2c072850d0b183666aa0fe9be1e48db8c8c8fa4491913` |

其余关键帧（三套模板/手改/续渲/AI 关闭/CLI 预览的 start/mid/end、逃生舱 t=0.2/0.8 预览、旧版基线帧与参考媒体帧）
以及全部 55 个日志、35 个探测 JSON、37 个 CLI/GPU 中间产物的路径、大小与 SHA-256 均在
[spec-34-release-acceptance.json](./spec-34-release-acceptance.json) 的 `artifacts` 分区记录。

## 4. 回退演练结果（3/3 通过，release-blocking）

| 步骤 | 结果 |
| :--- | :--- |
| 1. 隔离保存上一发布包 | 0aef9fe 包目录 `.scratch/release-acceptance-51/packages/previous` 与归档 `archives/hzloom-previous-0aef9fe.tar.gz`（SHA-256 `cb89713a...`）保留 |
| 2. 新版本应用用户改动 | 工程副本根 `.scratch/release-acceptance-51/data/acceptance/rollback/projects`；`legacy-analyzed` 修改名称、曲名/歌手/流派、频谱样式/主色、文字标题与手写笔记；`legacy-draft-minimal` 改名；`legacy-archived` 改名且保持归档 |
| 3. 启动任务并干净停止新队列 | 新版本全片任务运行中删除返回 409；取消终态 `status=cancelled, phase=cancelled`，保留 1 个有效帧；`stopped_cleanly=true`；Blender/FFmpeg 进程全部退出；新服务正常停止 |
| 4. 旧版恢复、读取与改动保留 | 0aef9fe 服务健康启动，读取全部旧工程/素材/特征/手改保护；9 项编辑值与 `notes.md` 内容逐项比对全部保留；旧版再保存工程名后重读仍保留全部用户改动 |
| 5. 总判定 | **PASSED**；任一编辑丢失、读取失败或进程未退出都会导致非零退出与报告 `status=failed`，阻止发布 |

## 5. 备注

- 本轮按任务指定使用 `origin/main` 之前的基线提交 `0aef9fe` 构建上一可运行发布包；当前 `origin/main` 已推进到 `b11b9bb`（包含独立工具链/双页签修复且为本分支祖先），后续发布可将 `--previous-revision` 指向新的上一验收提交。
- 旧版 `0aef9fe` 不认识新增元数据字段（读取时忽略、重新保存时丢弃），但用户可见旧字段与笔记在演练中完整保留；若未来改变旧字段格式须先扩展回退演练。
- 导出提速保持按路径独立开关，当前全部路径默认 `png_compression=15` 与逐帧 `write_still=True`；`#49` 为 NO-GO，功能发布不等待提速实验成功，详见
  [render-speedup-policy.md](../development/render-speedup-policy.md) 与本轮 [release notes](./spec-34-release-notes.md)。
