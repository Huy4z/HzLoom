# AI 建议预览应用与写入保护规则（Spec #34 / #47）

HzLoom 将 AI 定位为可选助手：所有手动制作、局部真渲染预览与全片导出流程均可在无模型配置、断网、超时或模型输出不合规时独立完成。

## 1. 先预览差异，再确认应用

- **自然语言调参**：新工作台先调用 `POST /api/projects/{project_id}/ai-tune/propose` 获取字段级 `before -> after` 差异与 `base_edit_version`，不修改工程；用户确认后再调用 `POST /api/projects/{project_id}/ai-tune/apply`。
- **AI 智能起手**：新工作台先调用 `POST /api/projects/{project_id}/ai-kickstart/propose` 获取参数差异和可复制的宣发灵感笔记草稿，用户确认后再调用 `POST /api/projects/{project_id}/ai-kickstart/apply`。
- **整份强校验与版本核对**：`apply` 必须携带 `expected_edit_version`（写入笔记时还须携带 `expected_notes_version`）。发现版本过期（409）、字段越界、格式无效或包含禁止动作（写文件、触发渲染、改素材/手改场景、删除数据等）时整份拒绝，零写入。
- **敏感字段单独授权**：修改 `template_id` 或曲目元数据（`track.title` / `track.artist` / `track.genre`）默认不勾选，必须由用户在界面单独勾选并在 `authorized_sensitive_fields` 中显式授权才会写入。
- **模型输入最小化**：发送给建议模型的上下文仅包含推荐所需的音频摘要、模板摘要、当前可调视觉组件与脱敏曲目字段，不发送 API Key、原始音频文件、内部磁盘路径或运行日志。

## 2. 手改元数据、自动起手与宣发笔记保护

- **手改曲目字段追踪**：通过 `PATCH /api/projects/{project_id}` 修改的曲目字段会按字段记录在 `track.manual_fields`（兼容旧工程的 `metadata_source == "manual"`）。上传、重新分析、AI 起手与一般调参均保护手改字段不被覆盖。
- **自动起手保护**：`auto_kickstart` 默认关闭，可在工作台 LLM 设置中随时关闭。仅对尚未运行起手且仍保持默认组件的新工程生效，同样遵守手改字段与已有笔记保护。若自动起手期间模型失败、超时或返回非法 JSON，仅保留未提交的本地默认建议提示，绝不作为成功结果自动写回工程。
- **宣发灵感笔记保护**：AI 起手生成的笔记先作为可复制草稿展示；已有手写笔记时，只有用户明确选择**追加（`append`）**或**替换（`replace`）**且 `expected_notes_version` 匹配才写入。

## 3. 兼容旧 HTTP 接口的保护行为说明

保留原有入口与 OpenAPI 契约（`POST /ai-kickstart`、`POST /ai-tune`、`POST /ai-tune/undo`）：

- `POST /api/projects/{project_id}/ai-tune`：复用同一套严格字段校验、越界拦截与敏感字段保护。若模型建议涉及 `template_id` 或 `track.*` 且未显式传入 `authorized_sensitive_fields`，将返回 `status="rejected", applied=false` 且不写入工程。
- `POST /api/projects/{project_id}/ai-kickstart`：保护已手改的曲目字段与已有的非空 `notes.md`；当未配置 Key、调用失败、超时或输出非法时仅记录状态提示，不再把确定性默认配置自动覆盖到工程设置或笔记中。
- `POST /api/projects/{project_id}/ai-tune/undo`（Spec #34 / #48）：按最近一次 AI 应用记录的字段级 `applied_changes`（`field` / `before` / `after`）逐项核对当前值。
  - **安全撤回**：仅还原本次 AI 修改过的字段，保留后来对其他无关字段（含视觉组件、曲目元数据及手改标记、工程名称等）的手动修改。
  - **冲突拒绝（零写入）**：若任一本次 AI 修改过的字段后来已被手动或其他操作改动，拒绝整次撤回、不写入任何部分还原内容，并在响应（`status="conflict"`、`conflict_fields`、`conflicts`）与工作台提示中明确列出冲突字段。
  - **幂等与跨工程隔离**：重复或并发撤回在已撤回或无快照时返回 `status="nothing_to_undo"` 且不触发磁盘写入；不同工程的 AI 建议、应用与撤回请求严格按 `project_id` 隔离，迟到回包不会影响当前已切换的工程。
