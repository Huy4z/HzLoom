# 分路径导出提速策略与旧档回退规范（Spec #34 / #50）

本文件记录 Ticket `#50` 基于 `#49` RTX 4060 实测结论制定的分路径默认策略、未验收路径（含 4K 与手改场景）的准入协议，以及回退旧配置与执行入口的兼容保证。

## 1. 当前默认结论（NO-GO：全路径维持旧默认值）

根据 `#49` 隔离实测报告 [png-compression-benchmark.md](../research/png-compression-benchmark.md) 与原始测量数据 [png-compression-benchmark-data.json](../research/measurements/png-compression-benchmark-data.json)，没有任何候选方案全部通过 Spec `#34` / `#32` 规定的采用门槛，因此**所有路径维持旧默认配置：`png_compression = 15` 与逐帧 `bpy.ops.render.render(write_still=True)`**。

维持旧默认值的实测依据：

1. **PNG 压缩档位（`10` / `5` / `0`）未通过峰值磁盘门槛（`<= 1.50x`）**：
   - Blender 5.1.2 按 `zlib_level = int(compression * 9 / 100)` 映射 zlib 压缩级别。现行基线 `15` 已是最小压缩档 `zlib level 1`；而 `10`、`5`、`0`（整个 `0..11` 区间）均等价坍缩为 `zlib level 0`（无压缩存储块）。
   - 标准 1080p60 20 秒（1,198 帧）3 组交替对照（`png15` vs `png5`）中，端到端中位耗时虽减少 `14.28%`（`552.84s -> 473.89s`），但帧文件与任务临时文件峰值从 `2.365 GB` 暴增至 `7.519 GB`（**`3.1788x`**），远超 `<= 1.50x` 上限，且 FFmpeg 编码中位耗时增加 `+1.02s`。
2. **批次渲染（`bpy.ops.render.render(animation=True)`，固定 `png_compression = 15`）未通过速度、画质与恢复门槛**：
   - 3 组交替短窗口对照（360 帧）端到端中位仅快 `1.88%`（`171.64s -> 168.41s`），三组方向不一致（`-0.99s`、`+1.57s`、`+3.89s`）且小于基线自然波动（`4.39s`）。
   - 关键帧 1/61/360 触发 Spec `#34` 画面一致性失败（帧 1 平均通道差 `3.91/255`、超 `16/255` 像素 `6.71%`），并破坏逐帧 `.part.png -> .png` 原子提交与离散缺帧续渲。

## 2. 分路径默认状态与代码护栏

分路径策略由 [`src/hzloom/render_speedup_policy.py`](../../src/hzloom/render_speedup_policy.py) 统一声明并接入 `RenderService`（`DEFAULT_RENDER_SPEEDUP_POLICY`）：

| 路径标识（`RenderSpeedupPathId`） | 覆盖范围 | 当前状态 | 默认 `png_compression` | 默认渲染循环 | 说明 |
| --- | --- | --- | ---: | --- | --- |
| `workbench_1080p60` | 工作台 `1080p60`（`1920x1080@60fps`） | `rejected_no_go` | `15` | `single_frame_write_still` | `#49` 实测 NO-GO，保持旧默认 |
| `workbench_4k` | 工作台 `4k60`/`4k30` 或 `>=3840x2160` | `unverified` | `15` | `single_frame_write_still` | 未经 4K 独立验证，禁止继承 1080p60 结论 |
| `custom_scene` | 任意分辨率/档位的手改 `scene.blend` | `unverified` | `15` | `single_frame_write_still` | 未经手改场景独立验证，禁止继承工作台结论 |
| `workbench_other` | `1080p30`、`2k60`、`2k30` 及其他自定义分辨率 | `unverified` | `15` | `single_frame_write_still` | 未验证路径默认保持旧值 |

代码护栏保证（fail-closed）：

- 任何 `status != "verified_enabled"` 的规则禁止配置非旧默认值（否则在构造 `RenderSpeedupPathRule` 时直接抛出 `ValueError`）。
- 仅当 `PathQualificationEvidence` 的 `path_id` 与目标路径精确匹配，且通过 `validate_qualification_evidence` 全部门槛时，才允许将该路径独立切换为 `verified_enabled`。
- 单个路径启用提速不会扩散至其他未验证路径。

## 3. 更改 4K 或手改场景默认值的准入协议

未来若提出新提速方案并希望改变 `workbench_4k` 或 `custom_scene` 的默认值，必须**分别为每条目标路径**在隔离真机环境完成独立验证并留存原始数据与命令，不得以 `1080p60` 工作台数据替代：

1. **试验次数**：每条目标路径至少执行 **1 次不计成绩的预跑**，随后按交替顺序（A/B 镜像配对）执行 **至少 3 组完整导出正式对照**（每次使用全新帧目录、关闭续渲）。
2. **时间门槛**：端到端总耗时中位数至少下降 **`>= 10.0%`**，全部配对方向一致变快，且中位改善量大于基线自然波动（极差）。
3. **空间门槛**：帧文件与该任务临时文件的峰值磁盘占用不超过旧默认值的 **`<= 1.50x`**，同时记录 FFmpeg 编码耗时变化。
4. **画质与音画同步**：
   - 无损 PNG 压缩调整要求关键样帧解码 RGB 逐像素 `0/255` 一致；渲染方式变化须满足 Spec `#34` 画面门槛（每通道平均差 `<= 2/255` 且超 `16/255` 像素 `<= 1%`）。
   - 保持所选分辨率、帧率、BT.709、H.264/AAC 与音画同步标准。
5. **恢复能力**：真实取消后仅补缺帧完成续渲，完整帧可执行严格只重编码（`encode_only=True`），新导出取消或失败时上一份已发布 MP4 保持可下载。

## 4. 回退到旧配置与执行入口的兼容保证

即使在隔离实验或未来某条路径启用提速后，随时可无损回退至旧配置与执行入口：

- **配置回退**：切回 `DEFAULT_RENDER_SPEEDUP_POLICY` / `LEGACY_RENDER_SPEEDUP_POLICY`（或请求显式传入 `png_compression=15`）即恢复 `png_compression = 15` 与逐帧 `write_still=True`。
- **已有成片持续可下载**：回退后旧公开地址 `GET /api/projects/{project_id}/output/{filename}` 继续返回上一份已发布 MP4；后续旧档渲染取消或失败不会破坏原有成片。
- **有效帧跨压缩档无缝续渲**：无损 PNG 压缩档位不改变 `RenderInputSignature` 与 `render_fingerprint`。输入一致时，回退至旧 HTTP 入口（`POST /api/projects/{project_id}/render` 或 `POST /api/projects/{project_id}/steps/render/rerun`，省略 `png_compression`）仅跳过已校验通过的有效帧并补渲缺帧；帧齐全时 `POST /api/projects/{project_id}/steps/encode/rerun` 仍可直接只重编码。若音频、模板、手改场景或参数已变更，则自动隔离旧帧并从第 1 帧重渲。
- **旧命令行入口保持默认**：`hzloom gpu-check` 与 `hzloom preview`（`PreviewRenderConfig`）保持 `png_compression = 15` 与逐帧 `write_still=True`。
