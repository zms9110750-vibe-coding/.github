# zms9110750-vibe-coding

这个组织用于存放 vibe coding 项目：由 LLM 写代码，由 agent 负责整个开发流程。

这些项目没有经过严格人工复核。作者并不了解仓库内容、代码、问题、框架或架构，也不对项目负责。使用前请自行评估和验证。

## 与个人账号的区别

- 本组织 `zms9110750-vibe-coding`：主要开发者是 AI。
- 个人账号 [`zms9110750`](https://github.com/zms9110750)：仓库的主要开发者是本人。

## 当前仓库

以下只是当前包含的仓库，不表示组织的固定主题或范围。

| 仓库 | 说明 |
| --- | --- |
| [dsh-usher](https://github.com/zms9110750-vibe-coding/dsh-usher) | 主会话路由与派发闸门，以及跨代理发图插件 `send_image` |
| [dsh-session-commits](https://github.com/zms9110750-vibe-coding/dsh-session-commits) | 每轮正常对话结束时，把会话工作区的 Git 快照提交到会话专用的孤立备份分支 |
| [dsh-tool-admission](https://github.com/zms9110750-vibe-coding/dsh-tool-admission) | 在工具调用执行前，按组与配置决定这次调用是否放行 |
| [dsh-fs-watch](https://github.com/zms9110750-vibe-coding/dsh-fs-watch) | 追踪工作区变化并注入上下文，在旧内容覆盖新内容前拦截 |
| [dsh-watchman](https://github.com/zms9110750-vibe-coding/dsh-watchman) | 子 AI 长时间运行时提醒主会话，并阻塞连续空转的目标 |

## 测试仓库

- [workflow-test](https://github.com/zms9110750-vibe-coding/workflow-test)：仅用于测试共享工作流，不属于共享规则的适用范围。

## 共享内容

- 共享文档与可复用工作流维护在 [.github](https://github.com/zms9110750-vibe-coding/.github) 仓库。
- 共享内容的变更请在 [.github Issues](https://github.com/zms9110750-vibe-coding/.github/issues) 提出。
- 各项目的安装、使用和开发说明见对应仓库自己的 README。

## 适用范围

共享规则适用于上面的项目仓库；`workflow-test` 仅用于工作流测试，不属于共享规则范围。
