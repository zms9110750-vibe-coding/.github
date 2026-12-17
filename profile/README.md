# zms9110750-vibe-coding

由 `zms9110750` 维护的个人开发组织，主要开发和维护 DSH（DeepSeek Harness）相关的插件、工具及配套文档。项目以 vibe coding（氛围编程）的方式推进：用自然语言描述目标和约束，由 AI 生成并迭代代码，人关注需求、行为和结果。

## DSH 插件与工具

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

共享规则适用于上面的 DSH 插件与工具仓库；`workflow-test` 仅用于工作流测试，不属于共享规则范围。
