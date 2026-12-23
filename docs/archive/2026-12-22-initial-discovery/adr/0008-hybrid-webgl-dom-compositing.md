# 采用 WebGL 统一画布与顶层原生 DOM 叠加的混合图层合成架构

为同时兼顾 GPU 音频响应视效（粒子、光晕、RGB 色散、震屏）与精致 2D 排版 HUD（毛玻璃卡片、中日文字体排版、进度条及后续同步歌词），我们决定将 `Background`、`Visualizer` 与 `PostFX` 全部收敛到单一 WebGL 合成画布中顺序渲染，而 `Overlay` 槽位保持为顶层原生 HTML/CSS/SVG DOM 层并通过轻量 CSS 相机变换与 `PostFX` 联动，离线导出捕获整页视口帧，而不是将所有图层统一光栅化进 WebGL 纹理。

## Considered Options

- **全图层光栅化进 WebGL（含 Overlay）**：`PostFX` 着色器可直接对文字和卡片施加 Bloom 或 RGB 色散，但彻底丧失原生 HTML/CSS 布局、`backdrop-filter` 毛玻璃与多语言排版能力，且大幅抬高 L3 **模块工厂**生成 HUD 模块的复杂度与跨域/字体光栅化风险。
- **每个视觉模块独立挂载 `<canvas>` 与 WebGL 上下文**：实现表面解耦，但浏览器限制单页 WebGL 上下文数量，且跨画布无法把背景与频谱统一送入 `PostFX` 后期着色器管线。

## Consequences

- 浏览器内所有 `Background` / `Visualizer`（含 Canvas2D 转纹理）与 `PostFX` 共享单一 WebGL 上下文与离屏渲染目标（FBO），模块不得私自创建独立 WebGL 上下文。
- `Overlay` 槽位的文字与卡片不受 WebGL 像素级后期（如 Bloom / RGB 色散）直接畸变，但可接收引擎下发的轻量 `overlayTransform`（如鼓点震屏位移/缩放）实现同步冲击感，且保持极致锐利。
- `PostFX` 槽位收敛为纯屏幕空间后期着色器链，漂浮粒子等音频驱动图形归属 `Visualizer` 槽位，使其天然经过 Bloom 与震屏后期。
