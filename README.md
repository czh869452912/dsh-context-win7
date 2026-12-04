# dsh-context for DeepSeek Harness Win7

本插件对齐 dsh-context v0.90.1，使用 DeepSeek Harness Win7 0.2.2 的 Python 3.8.10 Host。新版包含会话上下文卡片开关、折叠动画、命令行摘要描述和窄侧栏滚动修复。 [上游 Release](https://github.com/bowenliang123/dsh-context/releases/tag/v0.90.1)

浏览器入口取自 npm 的 `dsh-context@0.90.1`，发布提交为 `5d8f87c6e0ad5cee8148a91c57f9a614bac6e8c7`。旧版 Chromium 使用上游 OKLCH 调色板的 sRGB 色值。趋势条、工具标签与面板的行内颜色引用由 Harness CSS 兼容层处理的样式表变量。可用 `scripts/adapt_client.py <上游 lib/client.js> client/client.js` 复现适配。上游 SHA-256 为 `6529fbb6d20b67b0b438ebf55692780fcdea77bcaae4726cba240ebb5615b927`，适配后为 `2c42ce1e5d0daab15708d00297cddd4cab90ab5a5aed5bcd732475326b6f1f1f`。 [npm 发布包](https://www.npmjs.com/package/dsh-context/v/0.90.1)

## 安装

从 [GitHub Releases](https://github.com/czh869452912/dsh-context-win7/releases/latest) 下载插件 ZIP。退出 Web profile 后，在 Harness 安装目录执行以下命令，将路径替换为 ZIP 的实际位置。如果装过此仓库的旧版 `dsh-context-win7`，先执行 `dsh.bat plugin --profile web remove dsh-context-win7`。本版使用上游模块名 `dsh-context`，因此原始浏览器 bundle 可以直接装载。

```powershell
.\dsh.bat plugin --profile web add "C:\Downloads\dsh-context-win7-0.90.1-win7.2.zip"
.\dsh.bat --profile web
```

安装包可以用 `plugin --profile web pack <源码目录> <插件.zip>` 生成。卸载时先退出 profile，再执行 `dsh.bat plugin --profile web remove dsh-context`。

## Host 映射

Python 插件在宿主已认证的 Connection 上注册上游 `/api/dsh-context/*` 路由。会话读取沿用 `sessionQuery.observeSession`，支持运行中的会话和磁盘历史。请求时间线、当前及历史上下文、概况、Fleet、配置项和可解析的附件路径使用上游浏览器期望的字段。浏览器端 `/context` 执行原版命令并打开原版弹窗。

余额通过宿主账户服务或已配置的 DeepSeek API 提供。计价目录来自 models.dev，成功读取后缓存于 profile 的存储目录，断网时可继续使用近期缓存。总览将子 Agent 的计费用量计入其所属会话。后台任务等待最终作业事件，文件活动支持搜索命中明细及编辑行数，Fleet 显示转发、团队消息及结构化结算。图片预览使用独立的临时副本，停用插件后清理。

Host 按请求字段构建上下文详情，总览在日期请求中聚合日历，并以 Host 当地日期为图表锚点。较早的 win7.3 已增量维护当前上下文的 Token 汇总。win7.2 发布包曾在 Docker 内的 Windows 7 Ultimate SP1 x64 客体上验收，使用 [Harness Portable v0.2.2-rc.3-r2](https://github.com/czh869452912/deepseek-harness-win7/releases/tag/rc022-preview-20261123-r2-b0756568) 自带的 Python 3.8.10 和 Chromium 108。该轮验收覆盖真实 DeepSeek API Key 调用、用量与余额、冷启动读回、在线计价、总览、Context、Fleet、`/context` 和卸载。OAuth、x86 和完整历史兼容矩阵仍待验证，时间线的细粒度空闲和审批耗时算法仍待逐项对照。

## 验证

在宿主根目录运行插件目录中的 `tests/host_smoke.py --host . --workspace <临时目录> --phase fresh`，用宿主的 Python 3.8.10 解释器。它会打包、安装、写入一轮本地合成会话并启动 Web 服务。在第二个终端运行 `node tests/browser_smoke.cjs <同一临时目录> <playwright-core 模块路径> <浏览器可执行文件路径>`。浏览器完成后创建空的 `stop` 文件，待服务退出后顺序运行同一 Host 脚本的 `cold` 和 `removed` 阶段。
