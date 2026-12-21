# JS/TS 细则

## 元数据与项目文件

- 项目元数据：`package.json`。
- 项目文件：`package.json`。
- 项目集：workspace 声明（npm 为根 `package.json` 的 `workspaces`，pnpm 为 `pnpm-workspace.yaml`）。
- 扫盘以 `package.json` 查找项目；元数据可读取且格式合法时识别为项目；排除 `node_modules`。

## 元数据字段

- 项目名：`name`；缺失、为空或不是字符串时不算项目。
- 版本：`version`。
- 运行时目标：`engines.node`。
- 平台限制：`os`、`cpu`。
- 程序入口：`bin`。
- 类型声明：`types`、`typings`、`exports` 里的 `types` 条件。
- 测试脚本：`package.json` 的 `scripts.test` / `scripts.smoke` 存在时由独立 test 流程运行；存在 `scripts.build` 时会先执行构建。没有这些脚本时按没有测试处理；JS/TS 不根据测试专用元数据剔除产品包。

## 语言参数

语言由调用方参数指定，JS 和 TS 是两个不同的参数值；可直接人工输入。

## 打包

- 使用 npm 打包，产出 `.tgz`。
- 依赖 Node.js 运行环境，不包含 Node 运行时。
- 项目自己的工具链负责构建和类型检查。共享 compile 流程运行 `scripts.typecheck` 和 `scripts.build`；package 流程运行 `scripts.build`；test 流程对存在 `test`/`smoke` 的项目先运行 `scripts.build`（如果存在），再运行 `scripts.test`、`scripts.smoke`。需要额外构建步骤时应包含在 `build` 中。Node.js 原生运行 TypeScript 只支持可擦除语法，不读取 `tsconfig.json`，不做类型检查。
- 打包内容须可复现：相同输入产生相同内容，供与历史产物比较。

## 标准库 API 兼容与破坏判定

TypeScript 使用 `semver-checks` 比较公开类型 API 与基线，判断破坏、新增和无变化。
JavaScript 若提供 `.d.ts` 类型声明，同样按类型声明比较；没有类型声明时无法做类型 API 比较。
