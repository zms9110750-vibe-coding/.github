# .github

组织共享的可复用工作流、工作流模板与相关设计文档。

## 仓库内容

- `docs/`：共享工作流的设计说明。
  - [组织根仓库说明](docs/组织根仓库说明.md)
  - [目标平台](docs/目标平台.md)
  - [版本](docs/版本.md)
  - [发现内容](docs/发现内容.md)
  - [触发与发布](docs/触发与发布.md)
  - [C# 细则](docs/CSharp细则.md)
  - [JS/TS 细则](docs/JS-TS细则.md)
- `workflow-templates/`：GitHub“新建 workflow”中提供的调用方模板，包括 `org-dotgithub CI`、`org-dotgithub dev release`、`org-dotgithub pre release`、`org-dotgithub rc release`、`org-dotgithub manual trigger`。
- `.github/workflows/pipeline.yml`：共享 `workflow_call` 流水线。
- `actions/`：项目发现、编译检查、版本解析、打包与发布 Action。
- `scripts/`：流水线实际执行逻辑。
- `profile/README.md`：组织主页说明。

## 开始使用

### 1. 修改工作流参数

模板复制到目标仓库后，直接在 workflow 文件的 `with:` 中修改参数，不需要配置仓库变量。模板默认 `language: csharp`；TS/JS 仓库请改成 `ts` 或 `js`。`ci.yml` 中的 `compile-check`、`test`、`ci` 三处 `language` 和 `paths` 需要一起修改。

| 参数 | 设置 | 说明 |
| --- | --- | --- |
| `language` | 必填 | `csharp`、`js`、`ts`。 |
| `paths` | 可选 | 项目或项目集路径，JSON 数组字符串或换行分隔；`[]` 表示扫盘。 |
| `mode` | 可选 | `runtime-dependent` 或 `self-contained`，默认 `runtime-dependent`。 |
| `platforms` | 可选 | `self-contained` 模式的平台列表，JSON 数组，默认 `[]`；`mode: self-contained` 时必须非空。 |
| `semver` | 可选 | 设为 `true` 时，版本字符串按标准语义化版本处理。 |
| `version-source` | 可选 | `auto`、`semver`、`release`、`value`，默认 `auto`。 |
| `version` | 可选 | 版本作用对象名字，或 `version-source=value` 时的显式版本字符串。 |
| `version-metadata` | 可选 | 版本的 `+` 元数据内容，不带前导 `+`。 |

`paths` 示例：

```text
# TS/JS
'["packages/foo/package.json","packages/bar/package.json"]'
# C#
'["apps/bar/App.csproj","libs/foo/Foo.csproj"]'
```

GitHub Actions 的 reusable workflow 输入只支持字符串/布尔/数字，不支持原生数组，因此 `paths` 和 `platforms` 用 JSON 数组字符串传递。

共享 pipeline 每次调用只接受一个 `language` 和一组 `paths`。一个仓库有多个语言或多个项目集时，复制对应的 workflow 文件（或复制 job/调用），分别修改各自的参数。CI 可以按语言并行；发布阶段的多个直接版本调用会各自创建 Release，需要一次发布多个项目时应在同一个调用内由同一个 `language` 发现。如果多份 CI 都提供必需检查，需要给 `compile-check` 设置不同的 job `name` 并分别配置分支保护。

路径相对目标仓库根目录。项目发现规则见此文档：[发现内容](docs/发现内容.md)。

### 2. 添加调用方工作流

在目标仓库的 GitHub “新建 workflow”中选择本组织提供的模板，或复制 `workflow-templates/` 下对应的文件：

- `ci.yml`：PR 编译检查、独立测试与合并后的 `ci` 产物
- `dev.yml`：`dev` 预览发布
- `pre.yml`：`pre` 预览发布
- `rc.yml`：`rc` 预览发布与正式版草稿
- `manual.yml`：用于测试的 `workflow_dispatch` 手动触发模板，可手动填写阶段和全部调用参数

`manual.yml` 没有 PR、issue 或 milestone 事件，非 `ci` 阶段需要填写 `version` 或显式指定 `version-source`；手动 `pre` 不校验里程碑。手动触发会按参数创建真实的预览 Release / tag，请在测试仓库使用。

这些模板调用共享仓库的可复用工作流，并引用 `@main`。迁移已有仓库时，先移除或停用旧的 `ci/dev/pre/rc` 以及其它标签触发发布 workflow，避免同一事件同时触发新旧两套发布。

### 3. 配置权限与合并保护

- 调用仓库需要允许工作流申请 `contents: write`、`actions: write`、`issues: write` 权限；`compile-check` 和独立 test 作业只读取仓库，写权限仅用于内部产物上传/清理和发布作业。
- 在分支保护或规则集中，把 `compile-check` 设为必需状态检查（required status check）。该检查只由 `ci.yml` 模板提供。

权限和状态检查的说明见 [触发与发布](docs/触发与发布.md)。

## 阶段和版本作用对象

共享流水线按调用参数分为四个阶段：

| 阶段 | 触发 | 产物 |
| --- | --- | --- |
| `ci` | 任意 PR 合并 | Actions artifact，保留 90 天 |
| `dev` | 带版本作用对象的 PR 合并 | dev 预览发布 |
| `pre` | 带版本作用对象且里程碑进度已满的 issue 关闭 | pre 预览发布 |
| `rc` | 名字符合版本作用对象的里程碑关闭 | rc 预览发布与正式版草稿 |

版本作用对象是里程碑名字或版本 label 名字，可以是 `SemVer`、`release` 或有效版本字符串。`+` 开头的合法元数据 label 会作为版本的 `+` 元数据。完整规则见 [版本](docs/版本.md)。

发布单位由版本来源决定：

- 版本作用对象是有效版本字符串（或显式 `version-source=value`）时，本次发现的所有项目同时发布，版本相同。
- 版本作用对象是 `SemVer` 或 `release`（或显式对应版本来源）时，每个项目独立发布；先与已发布 Release 产物比较，产物相同则不进入后续打包发布流程，也不创建 tag/Release 或占用阶段序号。未发布草稿不参与比较。
- 项目名取项目元数据（C# 的 `PackageId` / `AssemblyName`，JS/TS 的 `package.json` `name`），不使用文件夹名。

## 其他说明

- `workflow-test` 仓库只用于测试共享工作流，不属于共享规则的适用范围。
- 共享工作流设计说明都在 `docs/` 中；发现、版本、平台、发布和语言细则分别见对应文档。
