# Changelog

格式参考 [Keep a Changelog](https://keepachangelog.com/)，版本号遵循语义化版本。

## [Unreleased]

## [0.1.0] - 2026-12-23

第一个版本：提交任务，由 worker 领取并执行，再查询结果。

### Added

- 服务端：内存任务队列和 HTTP 接口，支持提交、查询、按类型领取、上报成功或失败，以及 `/healthz`。接口契约见 `docs/api/openapi.yaml`。
- Python SDK：`Client` 和 `Worker`，附示例 worker。
- 命令行工具：`taskq submit`、`taskq get` 和 `taskq health`。
- Docker 镜像：`ghcr.io/tokyorendezvous/evolution-project1`，支持 amd64 和 arm64。
- 端到端测试：用真实的服务端、worker 和命令行工具验证完整流程。
- `/mentor` 技能：结合项目代码学习概念与原理的只读对话入口。
- `tester` 子 agent：依据契约独立编写端到端测试，与 SDK 的开发者分离。

### 已知限制

- 任务只保存在内存中，服务端重启后丢失；已结束的任务也不会清理，内存会持续增长。
- 没有重试和超时回收，worker 崩溃后任务会停在 `running`。
- 没有鉴权，不要暴露到本机以外。镜像在容器内监听所有地址，请用 `docker/compose.yaml` 启动，或用 `-p 127.0.0.1:8080:8080` 映射端口。
- SDK 和命令行工具只提供源码，没有发布安装包。
- 空闲连接较多时响应会变慢（#14）；同一端口可以启动两个服务端（#15）。
