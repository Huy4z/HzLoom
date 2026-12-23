# HzLoom

面向个人 B 站音乐分享的 **Blender 专业级音乐可视化工作台 + 轻量个人 AI Agent 工作流**。

核心主线：**输入本地原曲音频（WAV/MP3/FLAC）与可选图片 → Web 工作台选模板、调组件样式/位置并看 Blender 真画面局部预览（随时可开 `.blend` 精修）→ 一键输出高质量 1080p60 MP4**，辅以轻量、非强制的 AI 智能起手、自然语言调参与宣发灵感参考。

## 核心文档与入口

- **正式规格书（GitHub Issue）**：[#10 HzLoom 2.0 Spec](https://github.com/Huy4z/HzLoom/issues/10)
- **落地计划与里程碑**：[docs/plans/hzloom-v2-plan.md](./docs/plans/hzloom-v2-plan.md)
- **精简领域术语表**：[GLOSSARY.md](./GLOSSARY.md)
- **视觉参考图**：[赛博 HUD 风](./docs/assets/ref-01-cyber-hud.jpg) ｜ [插画氛围光效风](./docs/assets/ref-02-anime-ambient.jpg)
- **议题追踪规范**：[docs/agents/issue-tracker.md](./docs/agents/issue-tracker.md)
- **历史归档（v0.1 废弃方案）**：[docs/archive/2026-12-22-initial-discovery/](./docs/archive/2026-12-22-initial-discovery/)

## 技术栈概览（Ubuntu 26.04 + RTX 4060）

- **渲染与特效底座**：Blender 5.x（EEVEE GPU + Geometry Nodes + Compositor + AgX）+ 2D 高清 HUD 图层合成 + FFmpeg NVENC
- **后端与 Agent 编排**：Python（FastAPI + `uv` + Pydantic + OpenAI-Compatible SDK + `librosa`/`numpy`）
- **Web 工作台前端**：Vite + React + TypeScript（轻量 2D 拖拽对齐布局框 + 按需真渲染预览）
- **数据存储**：抽象 `ProjectStore` 仓储接口——首期「一曲一文件夹 + JSON」，后续曲目增多后平滑演进至 SQLite/数据库存储
