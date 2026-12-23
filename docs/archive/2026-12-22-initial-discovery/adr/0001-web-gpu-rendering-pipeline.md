# 采用 Web 图形渲染栈与 FFmpeg 硬件编码作为主渲染管线

为满足 1–3 天一更的轻松节奏，并同时覆盖精致 2D 排版 HUD（毛玻璃卡片、艺术字体、图标进度条）与 GPU 音频响应视效（放射频谱、光晕、粒子、色散），我们决定以 Web 渲染栈（WebGL / Three.js / Canvas2D + CSS/SVG 叠加）为核心渲染引擎，配合离线确定性帧捕获直出 FFmpeg NVENC 硬编码，而不采用 Blender、AI 视频生成或纯 Python GPU 渲染栈。

## Considered Options

- **Blender (Python API)**：3D 写实光影上限高，但单曲渲染与环境配置较重，AI Agent 盲写与迭代调试成本高，也不契合分层 2D/2.5D HUD 组合工作流。
- **AI 视频生成（ComfyUI 等）**：8GB 显存难以稳定生成 3–5 分钟长视频，画面时间一致性与精准音频卡点不可控。
- **纯 Python GPU 栈（ModernGL / Skia）**：单进程离屏导出快，但实现复杂排版 HUD、字体混排与实时交互预览的维护成本远高于浏览器栈。

## Consequences

- 浏览器本身即可提供 0 等待的 60fps 实时拖动预览，预览与离线导出共用同一套渲染代码。
- 离线导出需采用确定性时钟步进（而非真实时间录屏）来保证成片严格锁死 60fps 不掉帧。
