# dsh-context for DeepSeek Harness Win7

原版 dsh-context 0.87.2 的 Web 插件，配套 DeepSeek Harness Win7 0.2.2 rc022 的 Python 3.8.10 Host。

浏览器直接运行 npm 发布包中的 `lib/client.js`，包括原版 React、CSS、文案和 Cordis 插槽。发布包标识提交为 `cfec4e4f9a13fc506cbf7a455a69b1d7cf52b03e`。本仓库的 `client/client.js` SHA-256 为 `190de8540154f8063795565ff171d7f08170f94de60d379727f09fd26c50c125`。同时保留上游 Apache-2.0 授权、图标和插件元数据翻译。 [上游源码](https://github.com/bowenliang123/dsh-context/tree/cfec4e4f9a13fc506cbf7a455a69b1d7cf52b03e)

## 安装

先退出 Web profile。在 Harness 安装目录执行以下命令。如果装过此仓库的旧版 `dsh-context-win7`，先执行 `dsh.bat plugin --profile web remove dsh-context-win7`。本版使用上游模块名 `dsh-context`，因此原始浏览器 bundle 可以直接装载。

```powershell
.\dsh.bat plugin --profile web add .\.local_plugin\dsh-context-win7
.\dsh.bat --profile web
```

安装包可以用 `plugin --profile web pack <源码目录> <插件.zip>` 生成。卸载时先退出 profile，再执行 `dsh.bat plugin --profile web remove dsh-context`。

## Host 映射

Python 插件在宿主已认证的 Connection 上注册上游 `/api/dsh-context/*` 路由。会话读取沿用 `sessionQuery.observeSession`，支持运行中的会话和磁盘历史。请求时间线、当前及历史上下文、概况、Fleet、配置项和可解析的附件路径使用上游浏览器期望的字段。浏览器端 `/context` 执行原版命令并打开原版弹窗。

平台余额和在线计价目录尚未接入。文件和终端统计已映射常见 Win7 工具，后台作业、复杂文件变更以及跨 Agent 通讯的全量语义仍待逐项对照。附件路径由宿主存储提供，图片临时预览别名尚未实现。

## 验证

在宿主根目录运行插件目录中的 `tests/host_smoke.py --host . --workspace <临时目录> --phase fresh`，用宿主的 Python 3.8.10 解释器。它会打包、安装、写入一轮本地合成会话并启动 Web 服务。在第二个终端运行 `node tests/browser_smoke.cjs <同一临时目录> <playwright-core 模块路径> <浏览器可执行文件路径>`。浏览器完成后创建空的 `stop` 文件，待服务退出后顺序运行同一 Host 脚本的 `cold` 和 `removed` 阶段。
