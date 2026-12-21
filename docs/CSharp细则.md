# C# 细则

## 元数据与项目文件

- 项目元数据：`.csproj`（MSBuild XML）。
- 项目文件：`.csproj`。
- 项目集：`.slnx`；`.sln` 不计入。
- `.slnx` 是 XML，根元素为 `<Solution>`；项目由 `<Project Path="..."/>` 列出，可位于 `<Solution>` 下或 `<Folder>` 内；路径相对 `.slnx` 所在目录解析。
- 扫盘以 `.csproj` 查找项目；元数据可读取且格式合法时识别为项目。

## 元数据字段

- 项目名：`PackageId`；没有 `PackageId` 时使用 `AssemblyName`；两者都没有时使用 `.csproj` 文件名。文件夹名不作为项目名。
- 版本：`Version`；NuGet 包版本为 `PackageVersion`。
- 运行时目标：`TargetFramework`；多目标为 `TargetFrameworks`。
- 程序/库：`OutputType`；未声明按库。
- 测试项目：`IsTestProject` 为 `true` 时是测试项目；未设置或为 `false` 时不是测试项目。
- 平台限制：带平台的目标框架（如 `net8.0-windows`）、WPF 等平台限定依赖，以及外部二进制依赖的平台限制。

## 打包

- 库：`dotnet pack` 产出 `.nupkg`。
- 程序：`dotnet publish`，产物压缩为 `.zip`。依赖运行环境时按目标框架；自包含时按平台参数，运行时取项目元数据里最新的 .NET。
- 打包内容须可复现：相同输入产生相同内容，供与历史产物比较。

## 标准库 API 兼容与破坏判定

使用 `Microsoft.DotNet.ApiCompat.Tool` 对比当前与基线的程序集或 NuGet 包，判断 API 是否兼容及是否有破坏。
