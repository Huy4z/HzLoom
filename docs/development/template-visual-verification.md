# 模板视觉对照与第三套模板接入验证（Spec #34 / #45）

## 1. 固定对照环境

- 基线提交：`329f6f32cc69a429accc8a84f4cc726de850f3c6`（`329f6f3`）
- 本机硬件与工具：NVIDIA GeForce RTX 4060 Laptop GPU、Blender 5.1.2（OpenGL EEVEE）、FFmpeg 8.0.1（`h264_nvenc`）、系统锁定字体（Lato / DejaVu / URW Base35 / Noto CJK）
- 对照参数：640×360、30 fps、4 EEVEE samples、固定合成测试音频与封面/背景素材、`start_sec = 0.0`
- 验收门槛（`src/hzloom/visual_diff.py`）：
  - 全帧及 `title` / `cover` / `spectrum` 区域每通道平均差异 `<= 2/255`（`0.007843`）
  - 任一通道差值 `> 16/255` 的显著差异像素比例 `<= 1.0%`

## 2. 旧版 `329f6f3` 真机关键帧 RGB 对照结果

以下数据由 `tests/test_visual_baseline_gpu.py` 在同机隔离检出 `329f6f3` 与当前版本直接实测产出：

| 用例 | 覆盖内容 | 区域 | 平均通道差 (/255) | 显著差异像素 (>16/255) | 最大通道差 (/255) | 结论 |
| :--- | :--- | :--- | ---: | ---: | ---: | :---: |
| `cyber_en_default` | `cyber-hud` 默认样式 + 英文曲名 + 上传封面 | `full_frame` / `title` / `cover` / `spectrum` | `0.0000` | `0.000%` | `0.0` | PASS |
| `cyber_zh_nocov_custom` | `cyber-hud` 中文曲名 + 缺封面（默认音符图标）+ 圆形封面 + 柱状频谱 | `full_frame` / `title` / `cover` / `spectrum` | `0.0000` | `0.000%` | `0.0` | PASS |
| `anime_en_default` | `anime-ambient` 默认样式 + 英文曲名 + 插画背景 + 艺术字 + 隐藏封面 | `full_frame` / `title` / `cover` / `spectrum` | `0.0000` | `0.000%` | `0.0` | PASS |
| `anime_zh_custom` | `anime-ambient` 中文曲名 + 方形封面 + 径向频谱 + 进度条开启 | `full_frame` / `title` / `cover` / `spectrum` | `0.0000` | `0.000%` | `0.0` | PASS |
| `legacy_manual_scene` | 旧版手改场景 `legacy-manual-scene/scene.blend`（逃生舱来源） | `full_frame` / `title` / `cover` / `spectrum` | `0.0000` | `0.000%` | `0.0` | PASS |

- 统一 2D 图层入口（`src/hzloom/overlay.py` 及拆分后的 `overlay_typography.py`、`overlay_artwork.py`、`overlay_hud_badges.py`、`overlay_hud_card.py`、`overlay_artistic_text.py`）已迁移全部调用方并移除确认无调用方的旧 `src/hzloom/hud.py`，两套旧母版与手改场景保持零回归。

## 3. 第三套模板纯模板包接入验证（`templates/minimal-studio/`）

- 格式：HzLoom 2.0 模板包（`manifest.json` + 预构建 `master.blend` + `assets/vectors/studio_frame.png` + 可复现作者构建脚本 `build_template.py`），`render_script` 留空以走共用 `src/hzloom/blender_driver.py`。
- 刻意省略全部可选 3D 装饰对象（`HZ_Particles`、`HZ_CoverGlow`、`HZ_MiniEQ`、`HZ_AmbientOrb`、`HZ_ProgressFill` 等）与预建频谱对象，验证共用驱动按需装配频谱并安全跳过可选项。
- 无需修改后端模板列表、队列、渲染分发或前端写死分支，即可自动出现在 `GET /api/templates` 与工作台模板选择器，支持保存 5 组可调组件覆盖默认值、缺封面/有封面单帧预览、带声片段预览及全片 BT.709 H.264/AAC 导出（含中英文曲名）。
- 当模板包缺少必需素材或必需场景对象/节点（如 `HZ_Backdrop`）时，校验明确指出模板 ID 与具体缺项，且其他有效模板继续可用。

## 4. 兼容与回退保护

- `templates/cyber-hud/master.blend`、`templates/anime-ambient/master.blend` 与 `templates/cyber-hud/render_scene.py` 兼容入口均原样保留；如需退回旧母版，直接恢复对应模板目录下的 `master.blend` 即可，不影响工程数据与已保留样片（`tests/fixtures/reference-media/` SHA-256 锁定未变）。

## 5. 复跑命令

```bash
# 软件检查（无 GPU）
make lint && make check

# 真机视觉基线、第三套模板端到端与模板回归检查（确认 GPU 空闲后执行）
uv run --locked python -m pytest -s -m gpu \
  tests/test_visual_baseline_gpu.py \
  tests/test_third_template_gpu.py \
  tests/test_templates_gpu.py
```
