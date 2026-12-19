# dsh-context for DeepSeek Harness Win7

`0.97.0+win7.1` 适配了 [dsh-context 0.97.0](https://www.npmjs.com/package/dsh-context/v/0.97.0)。目标宿主是 DeepSeek Harness Win7 的 Web profile，使用 Python 3.8.10 和上游 [dsh 0.2.2-rc.3](https://github.com/deepseek-ai/deepseek-harness/tree/38a6a5c965aa99ab525161efb7cc5cf1fe62fced)。[上游兼容表](https://github.com/bowenliang123/dsh-context/blob/eeb3499426b31a154b031635946547040aa0564e/docs/compatibility.md) 对 0.2.2 系列从 rc.1 开始支持，rc.3 由本项目另行验证。

## 安装或升级

退出正在运行的 Web profile。在 Harness 安装目录打开 PowerShell，把下方路径换成实际 ZIP 路径。安装包可从[发布页](https://github.com/czh869452912/dsh-context-win7/releases)按版本获取，或按下文从源码打包。

已安装 `dsh-context` 的用户可以原地升级，包括 `0.90.1+win7.2` 和 `0.87.2+win7.3`。

```powershell
.\dsh.bat plugin --profile web upgrade "C:\Downloads\dsh-context-win7-0.97.0-win7.1.zip"
.\dsh.bat --profile web
```

首次安装请用 `add`。如果装过模块名为 `dsh-context-win7` 的早期版本，请先执行 `.\dsh.bat plugin --profile web remove dsh-context-win7`。

```powershell
.\dsh.bat plugin --profile web add "C:\Downloads\dsh-context-win7-0.97.0-win7.1.zip"
.\dsh.bat --profile web
```

重新加载已打开的页面。侧栏的“上下文洞察”显示会话总览，进入会话后可打开“上下文”和“多 Agent 编队”，也可在输入框执行 `/context`。时间线支持切换耗时、输出速度和缓存命中率。

查看已安装版本可用 `.\dsh.bat plugin --profile web versions dsh-context`。退出 Web profile 后，可用 `.\dsh.bat plugin --profile web rollback dsh-context` 回滚至保留的上一版，或用 `.\dsh.bat plugin --profile web remove dsh-context` 卸载。

## 兼容范围

- 浏览器使用原版 React 组件、样式和 Cordis 插槽。上游 `lib/client.js` 原样保存到 `client/client.js`，SHA-256 为 `8620b892b78b5f25305349e20dd79c759bfdf207083349317c1a6c0fab44e43a`。图标、授权文件、Cordis 补丁和八份语言文件均来自同一 npm 包。
- Chromium 108 的调色板在开发时生成，使用宿主锁定的浅色、深色主题和混色算法。插件通过 `webserver/index-inject` 只处理自己的样式标签，支持样式移除和重新挂载。无需轮询、监听鼠标移动或扫描正文。支持相应颜色语法的浏览器使用原生样式。运行时无需安装 Node.js 或额外的 Python 依赖。
- 插件只为自己的 `uiConversation` 调用补齐 0.97.0 缩略图引用省略的媒体类型。Win7 `v0.2.2-r3` 的 Session 命令只读取顶层 `attachmentId`，原版客户端发送嵌套引用。插件加载期间为当前会话服务提供兼容处理，只有缺少该字段时才通过原命令重试，并核对图片元数据。聊天区和上下文浏览器共用原有的权限校验与存储读取。已支持嵌套引用的宿主直接处理原请求。卸载插件会撤销兼容处理，无需修改宿主文件。
- `sessionPanelCard` 依赖宿主提供 `conversation.session.panel.section` 插槽。当前 rc.3 没有该插槽，原版客户端会跳过此卡片。时间线偏好使用新版 `defaultTimelineMetric`，可选 `duration`、`tps`、`cache`、`none`。
- Python Host 在已认证的 Connection 上提供 `/api/dsh-context/*`。运行中的会话共用增量统计，历史会话通过 `sessionQuery` 读取。详情缓存最多保留八个会话，总览单独保留精简统计。会话游标和详情修订号独立维护，历史详情可以分段读取。
- 针对 Win7 `v0.2.2-r3` 的会话列表和缓存接口差异，插件在加载期间兼容两种调用形式。启动后按工作区顺序最多检查八条记录，只为缺少索引、大小不超过 256 KiB 且不超过 2,000 个事件的当前格式非派生会话补建缓存。不会改写会话日志。较大的历史会话可按需打开。
- 总览跳过未开始首轮对话的空会话，按最近一次用户提问时间更新排序，按日期汇总请求、Token、费用和工具活动，并将子 Agent 的用量计入所属会话。余额通过宿主账户或已配置的 DeepSeek API 查询。计价目录来自 models.dev，可复用 profile 中的近期缓存。图片预览的临时副本在停用插件后清理。

## 源码打包和校验

在本仓库根目录执行。示例假定相邻目录有已准备好的宿主源码、Python 3.8.10 环境和锁定的前端产物。校验所用的 [npm 原包](https://registry.npmjs.org/dsh-context/-/dsh-context-0.97.0.tgz) 由开发者放在仓库外。上游源码提交为 [eeb34994](https://github.com/bowenliang123/dsh-context/tree/eeb3499426b31a154b031635946547040aa0564e)。

```powershell
$dsh = (Resolve-Path ..\deepseek-harness-win7).Path
$python = Join-Path $dsh '.venv\Scripts\python.exe'
$package = (Get-Location).Path
$work = Join-Path $dsh ('.goose\out\context-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
$zip = Join-Path $work 'dsh-context-win7-0.97.0-win7.1.zip'
$env:PYTHONPATH = "$package\python;$dsh"
$env:DSH_HOME = Join-Path $work 'home'
& $python -B scripts\verify_upstream.py C:\Downloads\dsh-context-0.97.0.tgz
node scripts\build_palette.mjs $dsh --check
node tests\image_ref.cjs
& $python -B -m pytest -q -p no:cacheprovider -p no:asyncio --basetemp "$work\pytest" tests\test_context.py
& $python -B tests\host_contract.py $dsh $work
& $python -B "$dsh\dsh.py" plugin --profile web pack $package $zip
```

`verify_upstream.py` 校验 npm SHA-512、逐字节比较原版文件，并核对 `package.json` 中的 Web 产物清单。更新调色板时先审查输入摘要和样式覆盖范围，再运行不带 `--check` 的生成命令。生成器不会执行上游浏览器 bundle。

## Web 集成验证

在宿主根目录，用上述变量执行以下步骤。每次使用全新的测试目录。测试用本地合成会话、固定价格和一张 1 × 1 PNG，不需要真实 API Key。

1. 运行 `& $python -B "$package\tests\host_smoke.py" --host $dsh --workspace $work --phase fresh --archive $zip --turns 141`。要测升级、回滚和再次升级，加上 `--upgrade-from <旧版插件.zip>`。
2. 看到 `READY` 后，在另一个终端执行 `node <插件目录>\tests\browser_smoke.cjs <测试目录> <playwright-core目录> <浏览器.exe>`。运行中的页面会触发一次追加。测试覆盖鉴权、总览、时间线、主题切换、指针移动时的样式读取、Fleet、缩略图和 `/context`。在测试目录创建空文件 `stop`，等待进程退出。
3. 使用相同的 `--host` 和 `--workspace`，运行 `--phase cold` 核对重启前后的历史。若加上 `--serve-cold`，再次执行浏览器测试后用 `stop-cold` 停服。最后运行 `--phase removed` 检查卸载。
4. 需要核对上游统计时，用 Node.js 22 和可信的锁定源码执行 `node tests\compare_timeline.cjs <宿主目录> <上游插件源码目录> <测试目录> <esbuild目录> <zod目录>`。该脚本将上游 TypeScript 和本地 rc.3 会话读取代码打包到内存，逐字段比较详情和活动统计。外部目录提供的价格由 Host 测试单独验证。

保留必要的日志和截图，确认测试进程退出后清理本轮专用目录。这些定向检查不覆盖 Win7 实机、完整 Portable 发布验收或真实账户扣费。
