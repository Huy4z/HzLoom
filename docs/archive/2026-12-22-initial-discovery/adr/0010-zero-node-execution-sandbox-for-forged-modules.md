# 模块工厂生成代码采用 Node 零执行沙盒与受限着色器原语边界

**模块工厂**依赖大语言模型（含 DeepSeek 等较弱编程模型）生成自定义**视觉模块**，而本地 Node.js 后端直接持有文件系统与 `~/.config/hzloom/secrets.json` API 密钥，且渲染管线依赖单一共享 WebGL 上下文（ADR 0008）。我们决定推行 **Node 宿主机零执行策略**与**受限模块 SDK 原语边界**：Node 侧永不 `import()` 或执行 AI 生成代码，仅做静态 AST 审查、类型检查与打包；元数据提取与冒烟验证全部在零网络无头 Chromium 沙盒内完成，本地工作台预览隔离于无 `allow-same-origin` 的 `<iframe sandbox="allow-scripts">`，且所有生成模块禁止直接访问底层 `WebGL2RenderingContext`。

## Considered Options

- **静态检查后直接由 Node `import()` 或 `node:vm` 读取模块 Schema**：实现少一步元数据抽取，但 `node:vm` 并非安全隔离边界，一旦 AST 静态规则被绕过，生成代码即可直接读取宿主机敏感文件与 API 密钥。
- **引入 Docker / Linux 容器隔离每次模块构建与冒烟测试**：隔离强度最高，但违背 ADR 0006 零 Docker 的轻量本地创作工具定位，并显著抬高 RTX 4060 GPU 透传与维护复杂度。
- **向生成代码开放裸 `WebGL2RenderingContext` 或完整 Three.js API**：图形自由度更高，但弱模型极易遗漏资源释放或污染共享 WebGL 上下文与 Ping-Pong FBO 状态，拖垮同画布其他**视觉模块**。

## Consequences

- `@hzloom/module-sdk` 按槽位提供受控工厂原语（`defineCanvas2DModule`、`defineShaderModule`、`definePostFXModule`、`defineDomOverlayModule`），由引擎托管全部 WebGL 纹理/FBO 生命周期与确定性注入，内置与自定义模块共用同一套接口契约。
- 候选模块在无头 Chromium 零网络沙盒通过验证时同步固化静态 `manifest.json`、`params.schema.json` 与 `defaults.json`，Node 后端、视觉导演 LLM 与校验器仅消费这些静态 JSON 产物。
- 官方内置 12 个模块保留在仓库源码中（只读），工厂产出的自定义模块统一以 `custom-*` 前缀落盘至 `<dataDir>/modules/<moduleId>/v<N>/` 不可变版本目录，由 `node:sqlite` 维护版本指针与启停状态。
