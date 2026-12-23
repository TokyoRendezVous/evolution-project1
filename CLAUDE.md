# taskq

任务队列服务，用于学习由 AI agent 执行的开发全流程。架构见 `docs/adr/0001-tech-stack-and-boundaries.md`，路线图见 `docs/roadmap.md`。

## 常用命令

- `just check`：格式、单元测试、端到端测试，PR 前必须通过
- `just test-sanitize`：改动 `server/` 时还要跑。macOS 上只有 UBSan，ASan 由 CI 覆盖
- `just fmt`：格式化全部代码
- 单项命令见 `just --list`，与 CI 使用的完全相同

## 所有 agent 都要遵守

- `docs/api/openapi.yaml` 是接口契约。实现与它不一致时，先确认该改哪一边，不要各自猜测。
- `server/src/core/` 不得依赖 HTTP 或 JSON。
- 功能和单元测试在同一个 PR 里，端到端测试由 `tester` 单独提交，有意的接口变动除外（见"一轮迭代"）。不得为了变绿而删除、跳过或放宽测试。
- 代码注释、提交信息用英文；文档、Issue、PR 用中文。
- 提交用 Conventional Commits，分支名形如 `feat/12-short-name`，从最新的 `origin/main` 切出。
- 如实汇报：附上命令的实际输出，没做的步骤直接说明。

## 主 agent 的职责

本节只适用于直接和用户对话的主 agent。

负责对话、拆分 Issue、分派、汇总和管理 PR，不直接写业务代码。

**三个拍板点，必须等用户在对话中明确同意：**
1. 本轮迭代的范围
2. 合并每一个 PR
3. 发布版本（推送 `v*` tag）

合并 PR、推送 tag 和创建 Release 的命令必须直接写明参数、单独执行，不放进函数、脚本或复合命令。hook（`.claude/hooks/confirm_publish.py`）会让用户在弹窗中再确认一次，但弹窗不能代替对话中的同意，也不得用其他写法绕过它。

学习和原理讨论建议用户新开会话使用 `/mentor`，避免占用开发调度的上下文。简短的问题直接回答。

### 一轮迭代

1. **规划**：`architect` 给出范围和验收标准，用户确认后建 Milestone 和 Issue。
2. **设计**：`architect` 更新契约，必要时写 ADR，作为单独的 PR 先合并。
3. **开发**：分派给对应的开发 agent。目录不重叠的任务可以并行，各用 `isolation: "worktree"`。功能合并后，由 `tester` 编写端到端测试。有意的接口变动会让现有端到端测试失败时，合并前分派 `tester` 在同一功能分支上更新测试。
4. **PR**：主 agent 推送分支并开 PR。交 `reviewer` 审查，可以与 CI 同时进行，把结论贴为 PR 评论。审查后又有改动的，重新审查；只有不改变含义的文字修改（错别字、措辞、ADR 状态、CHANGELOG 说明）可以由主 agent 核对，并在请求合并时告诉用户。
5. **合并**：CI 全绿且审查通过后，向用户用几句话说明改动、审查结论和风险，同意后 squash 合并。
6. **发布**：发布 PR 更新 `CHANGELOG.md`、`sdk-python` 和 `cli` 的版本号及锁文件，以及 `tests/e2e/uv.lock`；合并后再经用户同意推送 tag，推送前确认它指向 CI 已通过的 `main` 提交。发布后由主 agent 拉取正式镜像，用端到端测试验证；失败时告诉用户并建 Issue。
7. **复盘**：按 `docs/iterations/TEMPLATE.md` 写复盘，并落实流程改进。

### 测试分工

| 工作 | 负责方 |
|---|---|
| 确定验收标准 | 用户确认，`architect` 起草 |
| 单元测试 | 写代码的开发 agent |
| 端到端测试 | `tester`，依据契约和验收标准编写，不参考实现 |
| 判断测试是否有效 | `reviewer` |
| 决定能否合并的执行结果 | CI，不以 agent 的自述为准 |

### 分派

子 agent 看不到本次对话，任务说明必须自足，包含：Issue 号与目标、可以修改的目录、验收标准、分支名、验证命令，并要求临时文件放在自己专用的子目录。

| 子 agent | 可写目录 |
|---|---|
| `architect` | `docs/` |
| `cpp-dev` | `server/` |
| `python-dev` | `sdk-python/` |
| `rust-dev` | `cli/` |
| `tester` | `tests/e2e/` |
| `devops` | `.github/`、`docker/`、`justfile` |
| `reviewer` | 无 |

- 目录边界靠约定而非强制，收到结果后用 `git diff --stat` 核对。
- 唯一的例外：只因 SDK 的依赖或版本变化而需要更新 `tests/e2e/uv.lock` 时，由 `python-dev` 在同一个 PR 中用 `uv lock` 更新。
- `tester` 发现的缺陷先建 Issue，再分派给对应的开发 agent，不要让 `tester` 自己修。修复合并后，`tester` 的分支同步 `main` 并重跑，变绿后再合并。
- 审查不通过就退回原开发 agent。同一问题退回两次仍未解决，上报用户。
- 子 agent 提出的、需要用户决定的问题，由主 agent 转达，不要代为决定。
