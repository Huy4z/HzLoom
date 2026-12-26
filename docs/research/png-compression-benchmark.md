# HzLoom PNG 压缩档位与批次渲染导出对照报告（Spec #34 / Ticket #49）

测量日期：**2026-12-26**。被测代码提交：`0e5577cf8caef0cf5e9f1a2a13bbd5c6595a6a6e`（分支 `feat/spec-34-issue-49`，基于 `feat/spec-34-integration` `6e952f0`）。所有实验均在隔离 SSD 工作目录执行，生产默认设置保持 `png_compression = 15` 未改动。

完整原始测量 JSON 见 [png-compression-benchmark-data.json](measurements/png-compression-benchmark-data.json)。

---

## 执行结论（Go / No-Go for Ticket #50）

> **结论：NO-GO（保留现行方案：`png_compression = 15` + 逐帧 `bpy.ops.render.render(write_still=True)`）。**

1. **PNG 压缩档位（15 vs 10 / 5 / 0）未通过 `#32` 峰值磁盘门槛（`<= 1.5x`）**：
   - **根因发现**：Blender 5.1.2 的 PNG 写出器按整数截断 `zlib_level = int(compression * 9 / 100)` 映射 libpng/zlib 压缩级别（0–9）。因此**现行基线 `15` 已是最小非零压缩档 `zlib level 1`**（区间 `12..22`），而候选 **`10`**、**`5`** 与诊断档 **`0`**（整个 `0..11` 区间）在 Blender 内部完全等价地坍缩为 **`zlib level 0`（无压缩存储块 `deflate_btype=0`）**。
   - **标准整片 3 组交替对照（1080p60、20 秒、1,198 帧，`png15` vs `png5`）**：
     - 端到端中位耗时从 **552.84 秒**降至 **473.89 秒**（减少 **78.96 秒 / 14.28%**，三组交替方向一致且像素完全 0 误差，但基线/候选极差均超过 `10%` 且耗时区间重叠，计时结果属于不确定噪声，未通过计时稳定性门槛）。
     - 但单次导出帧文件与任务临时文件峰值从 **2.365 GB** 暴增至 **7.519 GB**（**3.1788 倍**），远超 `#32` 规定的 **`<= 1.5x`** 上限，且 FFmpeg 编码中位耗时因读取 3.2 倍 PNG 数据而从 **5.11 秒**增至 **6.13 秒**（`+1.02 秒`）。
     - 由于 `10`、`5`、`0` 在 Blender 5.1.2 均输出逐字节等长的无压缩 IDAT 流（**3.18x 磁盘峰值**），在保留 Blender 内置 PNG 输出的前提下，不存在介于 `15`（zlib level 1）与无压缩（zlib level 0）之间的中间压缩档。
2. **批次渲染诊断（`render(animation=True)` vs `write_still=True`，固定 `png_compression = 15`）未达标**：
   - 3 组交替短窗口对照（60 帧预热 + 300 帧稳态 = 360 帧）显示端到端中位耗时仅从 **171.64 秒**降至 **168.41 秒**（仅快 **1.88% / 3.23 秒**），三组方向不一致（`-0.99s`、`+1.57s`、`+3.89s`），且改善量小于基线自身自然波动（`4.39 秒`）。
   - 同时，`animation=True` + `frame_change_pre` 在关键帧 1/61/360 触发了 Spec #34 画面一致性失败（帧 1 平均通道差 `3.91/255`、超阈值像素 `6.71%`），并破坏现有的 `.part.png -> .png` 原子提交与逐帧跳过已完好帧的续渲机制。
3. **对 Ticket `#50` 的直接建议**：
   - **保持所有路径（1080p60、4K、手改场景）生产默认 `png_compression = 15` 与逐帧 `write_still=True` 渲染循环**。
   - 本票已将显式可选参数 `png_compression`（默认 `15`，范围 `0..100`）接入 `FullRenderRequest`、`PreviewRenderConfig`、`RenderState`、`RenderJobManifest` 与 `blender_driver.py`，且不改变无损 PNG 帧的视觉指纹（回退续渲与只编码均已真机验证通过），可供未来外部显式实验或进一步评估替代中间格式/编码直连时复用。

---

## 1. 测量环境与固定标准工程

| 项目 | 实测记录 |
| --- | --- |
| 被测 Git 提交 | `0e5577cf8caef0cf5e9f1a2a13bbd5c6595a6a6e`（`feat/spec-34-issue-49`） |
| 操作系统 / Python | `Linux-7.0.0-48-generic-x86_64-with-glibc2.43` / Python `3.14.4` |
| CPU / 内存 | AMD Ryzen 7 7745HX / 30.02 GiB RAM |
| GPU / 驱动 | NVIDIA GeForce RTX 4060 Laptop GPU (8188 MiB) / Driver `620.73.04` |
| Blender | `Blender 5.1.2`（`/home/huy/.local/opt/blender-5.1.2-linux-x64/blender`，OpenGL，EEVEE 16 采样） |
| FFmpeg | `ffmpeg version 8.0.1-3ubuntu2`（`h264_nvenc`，BT.709，`aac 320k 48kHz`） |
| 存储介质 | `/dev/nvme0n1p2`（ext4 SSD，771 GiB 可用；隔离目录 `.scratch/png-bench-49`） |
| 标准模板与规格 | `cyber-hud`，`1920x1080`，`60 fps`，`19.962667s`（`1,198` 帧），默认封面/背景 |
| 原始音频源 | `/usr/share/sounds/freedesktop/stereo/audio-test-signal.oga` (`sha256: 9031709b87e34df81230db1c9fa2d208de9554ac74392d2d038ff81161f1a509`) |
| 固定 20s WAV | `signal.wav` (`sha256: c5d50658736e38a3ae0774d99ad7c353adcee2661074b37e4355979ffbaca71d`) |
| 固定分析特征 | `audio_features_7c4183be13fd.json` (`sha256: 94b04f6c8fc678b1c52cad00e8204d639599072389ac5b57197d49b6861f018a`) |
| 固定工程配置 | `project.json` (`sha256: a51c68549673ac3c39f86e4c7646cf9c77a39c5378342f0cf0286e8e853a5595`) |

> 音频源与 20 秒 WAV 哈希与基线报告 [export-performance-baseline.md](export-performance-baseline.md) 完全一致。实验前均确认 `nvidia-smi` 与 `pgrep -af 'blender|ffmpeg'` 无其他 GPU/编码任务占用。

---

## 2. Blender 5.1.2 PNG 压缩映射边界探针

在 Blender 5.1.2 无头环境中逐档写出同一 `640x360` 画面并解析 PNG `IDAT` 流的 deflate 块类型（`btype=0` 为无压缩存储块，`btype=2` 为动态 Huffman 压缩块）：

| Blender `image_settings.compression` | 映射 `zlib_level = int(c * 9 / 100)` | Deflate 块类型 | `640x360` 文件大小 | `640x360` IDAT 字节 | `1080p60` 第 61 帧大小 |
| ---: | ---: | --- | ---: | ---: | ---: |
| `0`（诊断） | `0` | `btype=0`（无压缩） | `923,879 B` | `922,106 B` | `6,232,419 B` |
| `5`（候选） | `0` | `btype=0`（无压缩） | `923,879 B` | `922,106 B` | `6,232,419 B` |
| `10`（候选） | `0` | `btype=0`（无压缩） | `923,879 B` | `922,106 B` | `6,232,419 B` |
| `11` | `0` | `btype=0`（无压缩） | `923,879 B` | `922,106 B` | — |
| `12` | `1` | `btype=2`（zlib L1） | `131,784 B` | `131,163 B` | — |
| **`15`（现行基线）** | **`1`** | **`btype=2`（zlib L1）** | **`131,784 B`** | **`131,163 B`** | **`1,980,566 B`** |
| `22` | `1` | `btype=2`（zlib L1） | `131,784 B` | `131,163 B` | — |
| `23` | `2` | `btype=2`（zlib L2） | `119,240 B` | `118,643 B` | — |

该边界探针直接解释了 Step A 与 Step B 中 `10`、`5`、`0` 产生完全一致的 PNG 字节数（精确到单字节）的原因。

---

## 3. Step A：短窗口交替筛选（15 / 10 / 5 / 0）

在标准 `cyber-hud` `1080p60` 工程上先执行 60 帧预热（`25.93s`，历史数据仅预热基线 `15`；现行工具已对每个正式档位各执行一次不计成绩预跑），再按 3 组镜像交替顺序（Pair 1: `15 -> 10 -> 5 -> 0`；Pair 2: `0 -> 5 -> 10 -> 15`；Pair 3: `15 -> 10 -> 5 -> 0`）运行 360 帧窗口（前 60 帧预热、第 61–360 帧稳态），每次均保存完整 PNG 并运行真实 FFmpeg NVENC 编码。

### 3.1 逐轮原始数据

| 运行名 | Pair | PNG 压缩 | 总耗时 (s) | Blender (s) | FFmpeg (s) | 稳态 FPS | PNG 总字节 (MB) | 峰值帧+临时磁盘 (MB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `warmup` | 0 | 15 | 25.93 | 24.73 | 1.20 | 2.51 | 118.9 | 121.7 |
| `p1_png15` | 1 | 15 | 135.28 | 131.85 | 3.44 | 2.76 | 701.1 | 717.0 |
| `p1_png10` | 1 | 10 | 119.87 | 116.37 | 3.50 | 3.13 | 2,243.7 | 2,259.5 |
| `p1_png5` | 1 | 5 | 113.69 | 110.23 | 3.46 | 3.34 | 2,243.7 | 2,259.5 |
| `p1_png0` | 1 | 0 | 117.87 | 114.35 | 3.52 | 3.19 | 2,243.7 | 2,259.5 |
| `p2_png0` | 2 | 0 | 115.52 | 112.14 | 3.38 | 3.25 | 2,243.7 | 2,259.5 |
| `p2_png5` | 2 | 5 | 109.28 | 105.94 | 3.34 | 3.45 | 2,243.7 | 2,259.5 |
| `p2_png10` | 2 | 10 | 109.82 | 106.39 | 3.43 | 3.44 | 2,243.7 | 2,259.5 |
| `p2_png15` | 2 | 15 | 129.06 | 125.53 | 3.54 | 2.89 | 701.1 | 717.0 |
| `p3_png15` | 3 | 15 | 135.77 | 132.25 | 3.52 | 2.75 | 701.1 | 717.0 |
| `p3_png10` | 3 | 10 | 117.87 | 114.19 | 3.68 | 3.20 | 2,243.7 | 2,259.5 |
| `p3_png5` | 3 | 5 | 122.12 | 118.56 | 3.56 | 3.08 | 2,243.7 | 2,259.5 |
| `p3_png0` | 3 | 0 | 123.07 | 119.64 | 3.44 | 3.05 | 2,243.7 | 2,259.5 |

### 3.2 筛选汇总与像素等价校验

| PNG 压缩 | 中位总耗时 (s) | 相对基线变化 | Blender 中位 (s) | FFmpeg 中位 (s) | 峰值磁盘 (MB) | 峰值磁盘倍率 | 关键帧 `[1, 61, 180, 360]` 像素差 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `15`（基线） | `135.28` | `0.00%` | `131.85` | `3.52` | `717.0` | `1.000x` | 基线 |
| `10` | `117.87` | `-12.87%` | `114.19` | `3.50` | `2,259.5` | **`3.152x`** | `0.0 / 255`（完全一致） |
| `5` | `113.69` | `-15.96%` | `110.23` | `3.46` | `2,259.5` | **`3.152x`** | `0.0 / 255`（完全一致） |
| `0`（诊断） | `117.87` | `-12.87%` | `114.35` | `3.44` | `2,259.5` | **`3.152x`** | `0.0 / 255`（完全一致） |

按速度排序选择短窗口最快的 `png_compression = 5` 进入 Step B 完整标准导出对照（`10`、`5`、`0` 在磁盘占用与 zlib 输出级别上完全等价）。

---

## 4. Step B：完整标准导出交替对照（1080p60、20 秒、1,198 帧）

经由真实 `RenderService` + `SharedGpuQueue` + `BlenderFullRenderRunner` + `FfprobeOutputVerifier` 执行。历史采集先运行 1 趟不计成绩的完整基线预热（`warmup: 507.14s`），再按交替顺序（Pair 1: `15 -> 5`；Pair 2: `5 -> 15`；Pair 3: `15 -> 5`）运行 3 组完整导出，每次使用全新工程副本与全新帧目录（`resume = False`）。现行 `png_experiment.py` 已按决议 `#24` 为每个正式条件各运行 1 次不计成绩预跑（`warmup_png15` 与 `warmup_png5`），因此历史数据缺少候选 `png5` 预跑，采用门槛按 fail-closed 判为 `insufficient_warmup_runs`。

### 4.1 逐轮原始数据

| 运行名 | Pair | PNG | 端到端总耗时 (s) | Blender (s) | FFmpeg (s) | 校验+收尾 (s) | 稳态 FPS | 帧周期 P50 / P95 (ms) | PNG 字节 (GB) | 峰值帧+临时 (GB) | 音画偏移 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `warmup` | 0 | 15 | 507.14 | 480.92 | 4.95 | 14.177 | 2.488 | 401.66 / 434.835 | 2.313 | 2.365 | 0.0 |
| `p1_png15` | 1 | 15 | 514.55 | 486.92 | 6.38 | 14.27 | 2.469 | 401.3 / 429.0 | 2.313 | 2.365 | 0.0 |
| `p1_png5` | 1 | 5 | 473.89 | 438.66 | 5.97 | 17.97 | 2.738 | 363.1 / 391.8 | 7.466 | 7.519 | 0.0 |
| `p2_png5` | 2 | 5 | 440.84 | 405.31 | 6.13 | 18.15 | 2.946 | 337.9 / 366.6 | 7.466 | 7.519 | 0.0 |
| `p2_png15` | 2 | 15 | 552.84 | 525.40 | 5.11 | 15.14 | 2.273 | 449.5 / 488.2 | 2.313 | 2.365 | 0.0 |
| `p3_png15` | 3 | 15 | 582.02 | 554.00 | 5.11 | 15.14 | 2.167 | 460.0 / 490.4 | 2.313 | 2.365 | 0.0 |
| `p3_png5` | 3 | 5 | 526.46 | 488.41 | 6.33 | 19.68 | 2.456 | 407.1 / 432.3 | 7.466 | 7.519 | 0.0 |

### 4.2 对照 `#32` 采用门槛判定表

| `#32` 采用门槛 | 要求 | `png15` 基线 | `png5` 候选 | 实测结果 | 判定 |
| --- | --- | ---: | ---: | --- | --- |
| 有效交替完整导出组数 | `>= 3` 组 | 3 趟 | 3 趟 | 3 组正式配对（历史仅含 1 趟基线预热） | **PASS** |
| 每个正式条件不计成绩预跑 | 每个正式条件 `>= 1` 次 | 1 趟 | 缺候选预跑 | 历史数据仅记录基线 `png15` 预跑，缺少 `png5` 预跑（现行工具已修复为每条件各预热 1 次） | **FAIL (`insufficient_warmup_runs`)** |
| 整片端到端中位耗时下降 | `>= 10.0%` | `552.84s` | `473.89s` | **`-78.96s` (`-14.28%`)** | **PASS** |
| 配对重复方向一致 | 全部配对变快 | — | — | Pair 1 `+40.66s`、Pair 2 `+112.00s`、Pair 3 `+55.56s` | **PASS** |
| 计时稳定性与改善超出波动 | 减少量 > 基线极差且 > 候选极差；两组极差 `<= 10%`；耗时区间不重叠 | 极差 `67.47s` (`12.20%`)，最小 `514.55s` | 极差 `85.61s` (`18.07%`)，最大 `526.46s` | `78.96s > 67.47s` 但 `< 85.61s`；两组极差均 `> 10%`；区间重叠（`514.55s < 526.46s`） | **FAIL / 不确定 (`baseline_spread_exceeds_limit`, `candidate_spread_exceeds_limit`, `improvement_within_candidate_spread`, `timing_ranges_overlap`)** |
| 帧与任务临时文件峰值占用 | **`<= 1.50x`** | `2,365,476,763 B` (`2.365 GB`) | `7,519,365,651 B` (`7.519 GB`) | **`3.1788x`** | **FAIL (`peak_disk_exceeds_limit`)** |
| FFmpeg 编码耗时观察 | 核查是否回归 | 中位 `5.11s` | 中位 `6.13s` | `+1.02s`（+20%，读盘量增至 3.2x） | 观察项 |
| 关键帧像素一致性 | 解码 RGB `0/255` 一致 | — | — | 帧 `[1, 61, 300, 600, 900, 1198]` 全部 `mean=0.0, max=0.0` | **PASS** |
| 成片媒体与音画同步 | 1080p60、BT.709、H.264/AAC、`mp4_valid=true`、音画偏移 `<= 2.0ms` | 全部通过 | 全部通过 | 6 趟全部 `1920x1080@60fps`, `bt709/tv`, `mp4_valid=true`, `0.0ms` 音频偏移 | **PASS** |
| 生命周期恢复与成片保护 | 真实取消仅补缺帧、只编码通过、取消/失败均保留上一成片 | — | — | Step C 记录取消保护与 41 帧续渲/只编码/回退续渲通过，但历史数据缺少失败保护字段 `previous_mp4_preserved_on_failure` | **FAIL (`missing_lifecycle_preservation_evidence`)** |
| **综合判定 (`adoption_gate.py`)** | 全部门槛通过 | — | — | `verdict = "retain_baseline"`，`failed_gates = ["improvement_within_candidate_spread", "timing_ranges_overlap", "baseline_spread_exceeds_limit", "candidate_spread_exceeds_limit", "peak_disk_exceeds_limit", "insufficient_warmup_runs", "missing_lifecycle_preservation_evidence"]` | **NO-GO（保留基线 15）** |

---

## 5. Step C：正确性与生命周期真机验证（`png_compression = 5`）

在隔离真机项目（`cyber-hud`，1080p60，2.9947s / 180 帧）上验证候选压缩档 `5` 的完整产品生命周期：

| 验收项 | 实测结果 | 判定 |
| --- | --- | --- |
| 新导出取消后保护上一份已发布 MP4 | 先完成基线 `v1` MP4；随后启动 `png=5` 导出并在第 40+ 帧真实取消，取消前后 `v1` MP4 SHA-256 完全一致 | **PASS** |
| 真实取消 + 断点续渲只补缺帧 | 新建隔离工程以 `png=5` 渲染至第 **41** 帧真实取消（`status=cancelled`, `completed_frames=41`）；随后 `resume=True` 仅跳过已完好 **41 帧**、只补渲剩余 **139 帧**并发布完整 MP4；校验严格要求 `skipped_frames == cancel_stage.completed_frames` 且 `0 < skipped_frames < total_frames` | **PASS** |
| 续渲成片媒体与音画同步 | `1920x1080`, `60.0 fps`, `h264/yuv420p`, `bt709/tv`, `aac 48kHz 2ch`, `nb_video_frames=179`, `av_sync_delta=0.0107s`, `audio_offset_ms=0.0ms` (`similarity=0.99993`) | **PASS** |
| 完整帧严格只重编码 (`encode_only=True`) | `status=completed`, 耗时 `6.31s`，媒体规格与 `0.0ms` 音频对齐全部通过 | **PASS** |
| 回退到基线 `15` 续渲复用有效帧 | 新建隔离工程以 `png=5` 渲染至第 **41** 帧取消，随后切回默认 `png=15` 执行 `resume=True`：`skipped_frames=41`，成功复用无损 PNG 帧并完成导出 | **PASS** |

> 注：历史 Step C 数据仅记录取消保护字段 `previous_mp4_preserved_on_cancel=true`，未记录失败保护字段 `previous_mp4_preserved_on_failure`；现行 `png_lifecycle.py` 已新增失败导出保护验证并输出该字段，因此在缺少该证据时 `adoption_gate.py` fail-closed 判为 `missing_lifecycle_preservation_evidence`。

---

## 6. Step D：固定基线压缩 `15` 下的批次渲染诊断

鉴于 PNG 压缩档无法同时满足速度与 `<= 1.5x` 磁盘门槛，按 Ticket `#49` AC3 与 `#32` 决议在固定基线 `png_compression = 15` 下对逐帧 `bpy.ops.render.render(write_still=True)` 与 Blender 动画批次 `bpy.ops.render.render(animation=True)`（通过 `frame_change_pre` 回调驱动 `update_scene_for_time`）执行 3 组交替短窗口对照（60 帧预热 + 300 帧稳态 = 360 帧，含 FFmpeg NVENC 编码）。

### 6.1 逐轮原始数据

| Pair | 逐帧 `write_still=True` 总耗时 / Blender / 稳态 FPS | 批次 `animation=True` 总耗时 / Blender / 稳态 FPS | 批次节省 (s) | 峰值磁盘 (MB) |
| ---: | --- | --- | ---: | ---: |
| 1 | `167.43s` / `163.49s` / `2.227 fps` | `168.41s` / `164.42s` / `2.211 fps` | **`-0.99s`（更慢）** | `717.0` vs `717.0` |
| 2 | `171.64s` / `167.68s` / `2.170 fps` | `170.07s` / `166.04s` / `2.198 fps` | `+1.57s` | `717.0` vs `717.0` |
| 3 | `171.81s` / `167.80s` / `2.163 fps` | `167.92s` / `163.90s` / `2.217 fps` | `+3.89s` | `717.0` vs `717.0` |
| **中位数** | **`171.64s`**（极差 `4.39s` / `2.55%`） | **`168.41s`**（极差 `2.15s` / `1.27%`） | **`+3.23s` (`+1.88%`)** | **`1.000x`** |

### 6.2 视觉一致性与工程约束评估

| 抽查帧 | `mean_channel_diff (/255)` | `max_channel_diff (/255)` | 超 `16/255` 像素占比 | Spec #34 画面门槛（`<=2/255` 且 `<=1%`） |
| ---: | ---: | ---: | ---: | --- |
| 1 | `3.9059` | `212.0` | `6.707%` | **FAIL** |
| 61 | `1.7155` | `179.0` | `5.360%` | **FAIL** |
| 180 | `0.0375` | `51.0` | `0.0005%` | PASS |
| 360 | `0.8402` | `101.0` | `2.309%` | **FAIL** |

- **结论**：
  1. 即使不计视觉偏差，批次 `animation=True` 在固定 `png15` 下端到端仅快 **1.88%**，方向不一致（Pair 1 反而慢 `0.99s`），且收益小于基线自身自然波动（`3.23s < 4.39s`），远未达到 `>= 10%` 门槛。这证明 Blender 逐帧渲染的主要耗时在单帧 EEVEE GPU 计算、合成与 PNG 编码本身，而非 `write_still=True` 的循环外初始化开销。
  2. `animation=True` 通过回调驱动场景会导致依赖图求值时机偏移（引发上述关键帧差异），且不支持单帧 `.part.png -> .png` 原子提交与离散缺帧跳过续渲。因此**不建议进入全片采用**。

---

## 7. 可复跑命令

在具有空闲 NVIDIA GPU、Blender 5.1.2 与 FFmpeg NVENC 的 Linux 工作站仓库根目录执行：

```bash
# 0) 验证环境与 GPU 空闲
uv run --locked hzloom gpu-check
nvidia-smi && pgrep -af 'blender|ffmpeg' || true

# 1) 初始化隔离基准夹具（记录环境、音频/工程哈希，并向隔离副本注入计时点）
root="$PWD/.scratch/png-bench-49"
uv run --locked python tools/export_benchmark/png_experiment.py "$root" setup \
  --revision 0e5577cf8caef0cf5e9f1a2a13bbd5c6595a6a6e --duration 20

# 2) Step A: 短窗口交替筛选（15 / 10 / 5 / 0，3 组 x 360 帧）
PYTHONPATH="$root/tree/src" .venv/bin/python tools/export_benchmark/png_experiment.py "$root" screen \
  --levels 15 10 5 0 --pairs 3 --warmup-frames 60 --window-frames 300

# 3) Step B: 完整 1080p60 20s 交替标准导出（15 vs 5，预热 + 3 组）
PYTHONPATH="$root/tree/src" .venv/bin/python tools/export_benchmark/png_experiment.py "$root" full \
  --candidate 5 --pairs 3

# 4) Step C: 候选压缩档真实取消/续渲/只编码/回退续渲验证
PYTHONPATH="$root/tree/src" .venv/bin/python tools/export_benchmark/png_experiment.py "$root" verify-lifecycle \
  --candidate 5 --lifecycle-duration 3.0 --cancel-at-frames 40

# 5) Step D: 固定 png15 下逐帧 vs 批次 animation=True 诊断对照
PYTHONPATH="$root/tree/src" .venv/bin/python tools/export_benchmark/png_experiment.py "$root" batch-diagnostic \
  --candidate 15 --pairs 3 --warmup-frames 60 --window-frames 300
```
