# dsh-context for DeepSeek Harness Win7

原版 dsh-context 0.87.2 的 Web 插件，配套 DeepSeek Harness Win7 0.2.2 rc022 的 Python 3.8.10 Host。

浏览器复用 npm 发布包中的 `lib/client.js`，包括原版 React、CSS、文案和 Cordis 插槽。发布包标识提交为 `cfec4e4f9a13fc506cbf7a455a69b1d7cf52b03e`。本仓库的 `client/client.js` SHA-256 为 `4f003d3ee341fec4f407287fd21f35b0c1a81c195c11b688ad33c262a87757d3`。Chromium 108 的趋势条使用从上游中性色换算的 sRGB 颜色，支持 color-mix 的浏览器沿用上游声明。同时保留上游 Apache-2.0 授权、图标和插件元数据翻译。 [上游源码](https://github.com/bowenliang123/dsh-context/tree/cfec4e4f9a13fc506cbf7a455a69b1d7cf52b03e)

## 安装

从 [GitHub Releases](https://github.com/czh869452912/dsh-context-win7/releases/latest) 下载插件 ZIP。退出 Web profile 后，在 Harness 安装目录执行以下命令，将路径替换为 ZIP 的实际位置。如果装过此仓库的旧版 `dsh-context-win7`，先执行 `dsh.bat plugin --profile web remove dsh-context-win7`。本版使用上游模块名 `dsh-context`，因此原始浏览器 bundle 可以直接装载。

```powershell
.\dsh.bat plugin --profile web add "C:\Downloads\dsh-context-win7-0.87.2-win7.3.zip"
.\dsh.bat --profile web
```

安装包可以用 `plugin --profile web pack <源码目录> <插件.zip>` 生成。卸载时先退出 profile，再执行 `dsh.bat plugin --profile web remove dsh-context`。

## Host 映射

Python 插件在宿主已认证的 Connection 上注册上游 `/api/dsh-context/*` 路由。会话读取沿用 `sessionQuery.observeSession`，支持运行中的会话和磁盘历史。请求时间线、当前及历史上下文、概况、Fleet、配置项和可解析的附件路径使用上游浏览器期望的字段。浏览器端 `/context` 执行原版命令并打开原版弹窗。

余额通过宿主账户服务或已配置的 DeepSeek API 提供。计价目录来自 models.dev，成功读取后缓存于 profile 的存储目录，断网时可继续使用近期缓存。总览将子 Agent 的计费用量计入其所属会话。后台任务等待最终作业事件，文件活动支持搜索命中明细及编辑行数，Fleet 显示转发、团队消息及结构化结算。图片预览使用独立的临时副本，停用插件后清理。

win7.3 增量维护当前上下文的 Token 汇总，减少长会话首次打开时重复遍历历史的开销。win7.2 发布包曾在 Docker 内的 Windows 7 Ultimate SP1 x64 客体上验收，使用 [Harness Portable v0.2.2-rc.3-r2](https://github.com/czh869452912/deepseek-harness-win7/releases/tag/rc022-preview-20261123-r2-b0756568) 自带的 Python 3.8.10 和 Chromium 108。该轮验收覆盖真实 DeepSeek API Key 调用、用量与余额、冷启动读回、在线计价、总览、Context、Fleet、`/context` 和卸载。OAuth、x86 和完整历史兼容矩阵仍待验证，时间线的细粒度空闲和审批耗时算法仍待逐项对照。

## 验证

在宿主根目录运行插件目录中的 `tests/host_smoke.py --host . --workspace <临时目录> --phase fresh`，用宿主的 Python 3.8.10 解释器。它会打包、安装、写入一轮本地合成会话并启动 Web 服务。在第二个终端运行 `node tests/browser_smoke.cjs <同一临时目录> <playwright-core 模块路径> <浏览器可执行文件路径>`。浏览器完成后创建空的 `stop` 文件，待服务退出后顺序运行同一 Host 脚本的 `cold` 和 `removed` 阶段。
