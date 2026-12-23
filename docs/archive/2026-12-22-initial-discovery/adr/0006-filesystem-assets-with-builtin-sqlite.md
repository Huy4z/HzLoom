# 采用本地文件系统加 Node 内置 SQLite 持久化状态

为在个人电脑（Ubuntu 26.04 + Node v26.15）上实现零外部服务部署，同时具备类 n8n / Dify 的运行追踪与断点恢复能力，我们决定用本地文件系统目录存放大体积媒体与人类可读产物，用 Node.js 内置的 `node:sqlite` 单文件数据库记录**工作流运行**、节点日志、审批断点、LLM 提供商配置与**风格预设**索引，而不引入 PostgreSQL/Redis 或需要原生 C++ 编译的 `better-sqlite3`。

## Considered Options

- **PostgreSQL + Redis**：工业级并发与队列能力，但对本地单机创作工具运维负担过重。
- **第三方原生包 `better-sqlite3`**：生态成熟，但在 Ubuntu 26.04 + Node 26 新版本 ABI 下容易触发 `node-gyp` 编译失败风险。
- **纯零散 JSON 文件**：无数据库概念，但并发更新状态、回溯历史运行与查询节点日志较脆弱。

## Consequences

- 零 Docker、零原生 C++ 编译依赖，完全规避 Node 26 ABI 兼容风险。
- 媒体资产与最终**投稿包**直接以清晰目录结构暴露给文件管理器，便于用户直接检查和手动上传 B 站。
