# 开发与交付

## 开始独立任务

先用 `git status -sb` 检查当前分支和未提交改动。有其他任务的改动时，用独立工作树保留现场。以下示例中的分支名和工作树目录按任务替换。

```sh
git fetch origin main
git switch --no-track -c feat/short-name origin/main
git status -sb
```

需要独立工作树时，用 `git worktree add --no-track -b feat/short-name ../hzloom-short-name origin/main` 替代切换分支，进入新目录后再操作。继续已有 PR 时，使用该 PR 的分支。

首次使用检出目录时运行 `make setup`。它保留已有 Git 钩子和自定义配置。确认生效的 pre-commit 会调用 [项目钩子](../../.githooks/pre-commit)。该钩子拦截本地 `main` 上的直接提交，其他分支继续检查暂存内容。若在 `main` 被拦截，先核对基线和暂存内容，再用 `git switch -c feat/short-name` 保留改动。关联工作树的安装和单次启用方式见[合并与发布检查](../development/legacy-baseline.md#合并与发布检查)。

## 开发与验证

| 时机 | 操作 |
| --- | --- |
| 修改一个行为 | 从公开入口复现问题，运行 `uv run --locked python -m pytest tests/test_staged_quality.py`，替换为相关测试文件。用 `python -m pytest` 让仓库根目录参与模块查找。 |
| 修改类型或跨模块接口 | 运行 `uv run --locked mypy`，搜索直接调用方和旧协议测试。 |
| 提交前 | 运行 `make lint` 和 `git diff --cached --check`。用 `make format` 修复格式后重新检查并暂存。 |
| 完成交付前 | 运行 `make check`，覆盖非 GPU 后端、前端测试和构建。GPU 验收见下文。 |

遇到 Python 预算错误，按 [预算规则](../../tools/development/python_budget.py) 和 [基线比较逻辑](../../tools/development/quality.py) 拆分职责。已有超限项也受基线约束。暂存检查失败时，用 `git diff --cached` 核对实际提交的版本。

测试长时间无输出时，用 `-vv -x` 缩小到单个用例，检查进程和沙箱对设备、网络或临时目录的限制。需要额外权限时按运行环境的审批流程重跑受影响的命令。

## 委派模板

按文件或行为分配可独立验证的小任务。并行写入时让每个文件只有一个负责人。主 Agent 负责接口决策、集成、全量验证、提交和 PR。只读核对可省略写入和测试步骤。

```text
目标：一个可观察的行为或一个待核实的问题
范围：可修改的文件、只读参考、需保持兼容的接口
约束：沿用现有模式，只实现指定行为，保留其他人的改动
验收：给定输入、预期结果、相关测试命令和必要的类型或质量检查
交付：改动摘要、文件与行号、实际命令和结果、失败或未验证项
```

## PR 与 GPU 验收

1. 对照任务审查 `git diff origin/main...HEAD`，用 `git status -sb` 核对遗漏文件。提交修复后，推送当前功能分支并用 `gh pr create --base main` 创建 PR，附上验证结果与风险。
2. 用 `gh pr view --json url,headRefOid,statusCheckRollup` 确认 PR 最新提交与 `git rev-parse HEAD` 一致。查看 [GPU 变更分类器](../../tools/development/gpu_changes.py) 和 [CI 调用逻辑](../../.github/workflows/ci.yml)，确定本次改动是否需要受控真机记录。
3. 需要真机记录时，按[合并与发布检查](../development/legacy-baseline.md#合并与发布检查)让维护者确认专用 GPU 已空闲且保留给本次验收。在指向该 SHA 的受控 `hzloom-gpu-candidate/*` 分支或同一 SHA 的 `main` 上手动运行 [GPU verification](../../.github/workflows/gpu-verification.yml)，确认 `gpu_idle=true` 和环境审批。核对 `gpu-verification` 作业成功，再重跑先前失败的 PR 检查。本机 `HZLOOM_GPU_IDLE=1 make check-gpu` 仅用于已预留设备上的本地验证。
4. 用 `gh pr checks --watch` 等待检查，核对最新 SHA 上的 `software-required` 成功。新推送需要重新核对 SHA 和对应证据。若检查失败、缺少审批或运行器不可用，报告 PR 链接、受阻检查、日志链接和待办事项，区分本地通过与远端验收状态。
