# taskq

一个小型任务队列服务，用来学习由 AI agent 执行的软件开发全流程。

| 目录 | 内容 |
|---|---|
| `server/` | C++20 服务端 |
| `sdk-python/` | Python 客户端与 worker SDK |
| `cli/` | Rust 命令行工具 |
| `tests/e2e/` | 端到端测试 |
| `docs/` | 接口契约、ADR、路线图、复盘 |

## 开始使用

需要 CMake 3.24+、C++20 编译器、[uv](https://docs.astral.sh/uv/) 和 Rust。其余工具用 uv 安装：

```bash
uv tool install rust-just && uv tool install ninja && uv tool install clang-format==23.1.8
```

首次使用先装好固定版本的 Rust 工具链，避免并行任务同时触发安装：

```bash
rustup toolchain install
```

运行全部检查：

```bash
just check
```

启动服务：

```bash
just run
```

服务目前没有鉴权，默认只监听 `127.0.0.1`。

## 学习

新开一个会话，输入 `/mentor` 加上你的问题，例如：

```text
/mentor 为什么 core/ 不能依赖 HTTP？
```

它会结合本项目的代码讲解原理，不修改任何内容。"只读"由提示词约束；想要更强的限制，可以在计划模式下使用：文件编辑通常会被拦截，但 shell 命令不保证只读，实验演示也会受限；不要批准弹出的计划，否则会退出该模式。

## 开发流程

你只需要和主 agent 对话，由它把工作分派给 `.claude/agents/` 中的子 agent。规则见 [CLAUDE.md](CLAUDE.md)，计划见[路线图](docs/roadmap.md)。

合并 PR 和发布前，Claude Code 会弹窗请你确认，由 `.claude/hooks/confirm_publish.py` 触发，需要 Claude Code 2.1.314 以上和 `python3`。它检查整条命令的文字，所以仅仅提到这些命令时，或推送分支的命令中含有变量时，也会弹窗。

它只防止 agent 忘记规则，**不是安全边界**。已知绕过方式：

- 把命令放进脚本文件或 git、gh 别名，用变量或 `xargs` 拼出命令，或从文件读取请求内容
- 不经过 Bash 工具，例如在浏览器或终端面板中操作
- 修改或停用 hook 本身

另外两种情况需要留意：

- 从没有这个 hook 的旧分支或旧 worktree 启动会话时，不会弹窗，也没有提示。
- 缺少 `python3` 或 hook 出错时，会拦下所有 Bash 命令，直到修好为止。

要真正防住，需要让 agent 使用独立的 GitHub 账号，并要求你批准才能合并。
