# dsh-context-win7

DeepSeek Harness Win7 的原生 Cordis 插件。基于上游
[dsh-context 0.87.2](https://github.com/bowenliang123/dsh-context/tree/dafccf280bedba25bec4923d259411e143051613)
的功能设计，采用 Apache-2.0 授权。

适用于 DeepSeek Harness Win7 0.2.2 的 rc022 Web 宿主和 Python 3.8.10。安装包含预编译浏览器脚本，运行时仅使用宿主提供的服务和 Python 标准库。

## 安装

退出正在运行的 Web profile，在 Harness 安装目录执行以下命令。最后用打印的 Web URL 打开页面。

```powershell
.\dsh.bat plugin --profile web add .\.local_plugin\dsh-context-win7
.\dsh.bat --profile web
```

也可以用 `plugin --profile web pack <源码目录> <插件.zip>` 打包后安装 ZIP。卸载命令为 `dsh.bat plugin --profile web remove dsh-context-win7`，退出 Web profile 后执行。

## 功能

- **Context Insights** 在主侧栏打开跨会话总览，查看 UTC 日用量、活跃会话、常用工具和技能，按标题筛选并跳转。
- **Context** 在会话页签或右栏打开，查看记录用量、估算组成、请求时间线、最近事件和命令预览。
- **Fleet** 展示当前 Agent、父级和直接子 Agent，并通过宿主导航打开会话。
- **/context** 在 Web 聊天中打开当前会话的 Context 对话框，也提供 Host 文本命令。

页面打开时读取最新快照，可点 Refresh 再次读取。统计沿用宿主逻辑会话读取和计费 token 字段。上下文组成采用宿主的启发式估算。跨会话总览的工具和技能榜按入选活跃会话的完整记录统计。迁移版当前使用英文界面，暂缺上游的费用估算、实时推送、提示词偏好和附件浏览。

## 开发

从插件仓库根目录运行 `python scripts/build_client.py`，用 Python 3.8.10 重新生成 Client bundle、Typert 描述和哈希。更换宿主固定版本时应先验证实际兼容性，再调整构建脚本中的目标提交。

## 验证

在宿主根目录用 Python 3.8.10 运行 `tests/host_smoke.py --host . --workspace <新建的临时目录> --phase fresh`。脚本会安装 ZIP、离线生成会话、检查 Host 命令并启动临时 Web 服务。在第二个终端运行 `node tests/browser_smoke.cjs <同一临时目录> <playwright-core 模块路径> <浏览器可执行文件路径>`。浏览器完成后在临时目录创建空的 `stop` 文件，等服务退出，再顺序运行同一 Host 脚本的 `cold` 和 `removed` 阶段。
