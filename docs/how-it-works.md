# 工作原理与排查

## 组成

| 模块 | 作用 |
| --- | --- |
| `litdownloader.engine` | 命令行和主流程：读清单 → 查重 → 提交下载 → 核对 PDF → 保存（文件夹 / Zotero）→ 清理；逐篇保存状态，可续跑 |
| `litdownloader.broker` | 常驻的浏览器进程：所有出版社共用**一个**浏览器和一份登录资料，按队列逐篇下载 |
| `litdownloader.gui` | 图形界面“文献下载工具”（tkinter）。只是前台：写清单、启动 `engine`、显示任务记录 |
| `litdownloader.watch` | Agent 在后台运行时，显示在桌面上的进度窗口 |
| `litdownloader.resolve` | 把一行文字变成 DOI：有 DOI 直接用，没有就按题目查 Crossref |
| `litdownloader.inputs` | 读 xlsx / csv / tsv / txt 清单，提取并规范 DOI（不依赖第三方库） |
| `litdownloader.library` | 文件夹库：按“作者_年份_题目”命名，维护索引和 BibTeX / RIS / CSV |
| `litdownloader.zotero` | Zotero 本地接口：查重、导入、核实、连接检查；用户授权后给已有条目补 PDF、加分类（`Writer`） |
| `litdownloader.common` | 数据文件夹位置、文件锁、Windows 桌面/窗口/提示框、在用户桌面启动进程 |

真正访问出版社页面的是 [InstSci](https://github.com/Rimagination/instsci) 的 `PublisherBatchDownloader`；`broker` 继承它并替换了等待人工、取消、登录判断等环节。

## 数据文件夹

位置的确定顺序：命令行 `--home` → 环境变量 `LITDL_HOME` → `%APPDATA%\LitDownloader\home.txt`（安装包写入安装位置；`setup --data-home` 也写这里）→ 默认 `%USERPROFILE%\LitDownloader`。

默认不放在 AppData：从应用商店/MSIX 打包的应用（例如 Claude 桌面版）里启动的程序，写入 AppData 的新文件会被系统重定向到该应用的私有目录（`%LOCALAPPDATA%\Packages\<应用>\LocalCache`），HKCU 注册表的写入也一样。这样在 AI 助手里运行的 `litdl` 和用户自己打开的窗口会各用一份数据：下载的 PDF 在资源管理器里看不到，登录状态也不共享。用户文件夹根目录下的写入不会被重定向。数据文件夹仍被重定向时，`litdl doctor` 和任务日志会给出提示。

```
<数据文件夹>
├─ settings.json        设置（学校、保存方式、Zotero 分类、下载节奏、未订阅的出版社）
├─ library\             文件夹库（位置可在设置里改）：PDF、index.json、references.bib / .ris、index.csv
├─ runs\<run>\state\    每次任务：task.json、records.json、run.log、report.md
└─ data\
   ├─ browser\          浏览器组件（只下载一次，约 540 MB）
   ├─ component.json    浏览器组件下载/导入的进度（component.lock、component.stop、component.log 同在 data 下）
   ├─ instsci\          下载核心的配置、浏览器登录资料（chrome-profile）、学校登录 Cookie
   ├─ broker\           浏览器进程的状态、任务队列、日志（broker.log）
   ├─ lists\            get 命令和界面生成的清单
   ├─ zotero_write.json Zotero 给本工具的修改授权（本地接口的 key；或用户拒绝/“以后再说”的时间）
   └─ tmp\              本工具和浏览器的临时文件（TEMP/TMP 都指到这里）
```

用安装包安装时，程序本体在同一个文件夹的 `app\` 里，升级只替换它。程序运行时不往数据文件夹以外写东西（Zotero 自己的存储除外）。电脑上原先装过 InstSci 的话，首次运行会把 `~\.instsci` 里的配置和登录资料**只读复制**一份过来。

## 一个浏览器，长期存活

- 下载浏览器由 `broker` 进程独占，所有出版社共用同一个浏览器窗口和登录资料，所以验证和登录状态在整个任务期间、以及后续任务中延续。空闲 60 分钟后自动关闭。
- 学校统一身份认证用的多是“会话 Cookie”，浏览器一关就丢。`broker` 每处理完一篇就把当前 Cookie 存到 `data\instsci\carsi_cookies`，下次启动浏览器时补回去，所以一般不用反复登录；学校服务器端的会话过期后（通常几小时）仍需重新登录一次。
- 浏览器进程不在调用它的命令的进程树里：命令被终端超时杀掉、Agent 清理进程树，都不会带走浏览器，重新运行命令即可接着用。

### 浏览器为什么一定出现在你的桌面上

AI Agent 常在隐藏的桌面或沙箱里运行命令，由它直接启动的浏览器你是看不到的。因此：

- 命令在用户桌面上运行时：用 `CreateProcess` 显式指定 `WinSta0\Default`，并经一个立即退出的跳板进程启动 `broker`。
- 命令在隐藏桌面上运行时：优先让系统的 WMI 服务（`Win32_Process.Create`）创建 `broker`，它不属于沙箱。
- 命令在 Windows 会话 0（服务会话）里运行时，例如经 SSH 或后台服务启动的 Agent：上面两种方式启动的进程都还留在会话 0，任何屏幕上都看不到。这时注册一个一次性的计划任务，身份是同一账户的交互式令牌（`TASK_LOGON_INTERACTIVE_TOKEN`，不需要管理员权限），由任务计划程序把 `broker`、进度窗口或主窗口启动到该账户登录着的桌面（本机或远程桌面），任务随即删除，删除不影响已启动的程序。这个账户没有登录任何桌面时，命令会停止并说明原因。
- `broker` 启动后自报所在桌面和会话，不在 `WinSta0\Default` 或落在会话 0 就换一种方式重启。输出里的 `[浏览器] … 用户桌面（WinSta0\Default，会话 N），窗口已显示` 就是确认。
- 排查用：环境变量 `LITDL_LAUNCH=CreateProcess|WMI|Task` 可以强制只用其中一种方式。

## 人机验证与登录

- **不做**自动点击或破解验证码。浏览器本身能通过多数“无需点击”的检查，所以检测到验证页后先等十几秒，自动过了就不打扰你。
- 确实需要人工时：把浏览器窗口恢复、置顶、取得焦点，同时在浏览器所在屏幕的右下角显示提示卡片（`alert.py`，由 `broker` 另起一个小进程，因为 Tk 不能和浏览器自动化共用线程；起不来时退回 Windows 自带的消息框）。卡片每秒读一次 `broker` 的状态，验证或登录完成就自行关闭，`broker` 也会在结束时关掉它；卡片上可以显示浏览器、稍后或跳过这一篇。一直没完成则每隔几分钟再提醒，单次最多等 15 分钟，超时记为“人机验证/机构登录未完成”，下次运行会重试。
- **单篇超时先跳过**：一篇处理超过设置的时长（默认 5 分钟，`settings.json` 的 `skip_after`，秒；0 为不限）仍没下载成功，就取消这一篇、记为“超时，已先跳过”，继续下一篇；重跑和“重试未成功的”都会再试它。等待你做人机验证或学校登录的时间不算在内。关闭超时（或设得比 6 分钟还长）时，一篇超过 5 分钟仍没进展会提示“可能卡住”，并给出跳过的命令。
- ScienceDirect 的验证大约 30 分钟有效，过期后再次验证属于网站规则。
- 排查用：数据文件夹里放一个 `data\broker\trace.flag` 文件（或设环境变量 `LITDL_TRACE=1`），`broker.log` 会实时记下每一步。

## 网络（代理）

联网分两项，设置互不影响：

- **下载浏览器**（打开出版社和学校网页）：`settings.json` 的 `proxy`。`{"mode": "direct"}`（新安装的默认，首次设置完成时写入：环境变量 `NO_PROXY=*`，浏览器加 `--no-proxy-server`，完全不经代理）、`{"mode": "system"}`（跟随 Windows 的代理设置；0.10.2 之前装的、设置里没有这一项的仍按这个）或 `{"mode": "custom", "server": "http://127.0.0.1:7890"}`（只让下载浏览器走这个代理）。浏览器启动时记下当时的代理设置，设置改了就在下一篇之前重启浏览器。经代理访问出版社容易被当成异常访问，所以默认直连。
- **下载浏览器组件、按题目查 DOI（Crossref）**：`settings.json` 的 `component_proxy`，`{"mode": "auto"|"system"|"direct"|"custom", "server": …}`，默认 `auto`。`auto` 依次尝试：系统代理（启动时环境变量 `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY`，没有就读 Windows 的代理设置）→ 下载浏览器用的指定代理（如果有）→ 直连；一种连不上就换下一种。这两样只是普通的 HTTPS 下载，走代理不影响出版社那边，而组件约 540 MB，直连往往很慢。`system` 读的是 Windows 的代理设置本身，不受上面 `NO_PROXY=*` 影响。SOCKS 代理不支持（会提示改用 HTTP 端口）。

Zotero 是本机接口，从不经过代理。“设置 → 网络”的“测试”同时检查两项，并对每种方式下载组件压缩包的前 32 MB 测速（`component.probe`）。

## 浏览器组件

下载浏览器是 CloakBrowser 的 Chromium（版本由 cloakbrowser 包决定，Windows 上是 `cloakbrowser-windows-x64.zip`，约 540 MB，解压后约 540 MB）。本工具自己下载它（`component.py`），不用 cloakbrowser 自带的下载：

- 地址先试 `cloakbrowser.dev`（301 到 GitHub Releases），再试 GitHub Releases；按上面 `component_proxy` 的方式逐个尝试。
- 先下载 `SHA256SUMS` 和 `SHA256SUMS.sig`，用 cloakbrowser 内置的 Ed25519 公钥验证签名和版本号，再下载压缩包到 `<组件文件夹>\cloakbrowser-windows-x64.zip.<版本>.part`。中断后用 HTTP Range 从断点继续；断线自动重试（每种方式连续失败几次没有进展才换下一种）；SHA-256 不对就删掉重下一次，仍不对则报错。校验通过后解压到临时文件夹，确认有 `chrome.exe` 再改名为 `chromium-<版本>`，删除压缩包。
- 同一时间只有一个下载（`data\component.lock`）。进度写在 `data\component.json`（约每秒一次），界面的状态栏和“设置 → 浏览器组件”页读它；日志里每 15 秒一行 `[浏览器组件] 已下载 …`，60 秒后仍低于 300 KB/s 会提示怎么办。`litdl browser stop` 或界面的“停止”放一个 `data\component.stop` 标志，下载在下一块数据时停下，已下载的部分保留。
- 什么时候下载：完成首次设置时（默认勾选“在后台下载”）、在“设置 → 浏览器组件”点“现在下载”、`litdl browser download`，或者开始下载文献时还没有组件（命令和界面会先等它下载完）。
- 导入（`litdl browser import`，界面“导入…”）：压缩包要通过同样的签名校验——旁边有 `SHA256SUMS` 和 `.sig` 就用本地的，否则联网取；都没有就拒绝并说明。文件夹（另一台电脑上的 `chromium-<版本>`）没法验证来源，名字或 `chrome.exe` 的版本号必须对上，复制而不是移动。
- 位置：默认 `data\browser`；`settings.json` 的 `browser_dir`（安装时可选，或“设置 → 浏览器组件 → 更改…”、`litdl setup --browser-dir`）可以放到别处。更改时先关闭下载浏览器，再把已下载的组件整个移过去；正在下载组件时不能改；不能放进程序文件夹 `app`（升级会替换）或 AppData 下。

## 学校没有订阅

- 页面已显示本校身份但没有全文，或者“学校登录 → 回到出版社”之后 30 秒内又被送回机构选择页：判定为“学校未订阅该期刊（已确认）”，重跑不再尝试。
- 整个出版社都没买：`litdl skip-publisher <名称>` 或在界面设置里勾选，之后该出版社的条目直接跳过；`unskip-publisher` 撤销。

## 题目找 DOI

- 一行里出现 DOI 就用 DOI（一行多个则各算一篇）；否则去掉开头的编号，当作题目用 Crossref `query.bibliographic` 检索。请求里不带邮箱等个人信息。
- 自动采用的条件：归一化后的题目相似度 ≥ 0.92，且没有别的候选与它相差在 0.05 以内；若接近的只是同一题目的预印本，取正式发表的那篇。其余情况一律返回候选让人选。
- 检索结果缓存 30 天（`data\resolve_cache.json`）。

## PDF 核对

下载到的文件要同时满足：

- 是 PDF、能解析、正文不少于 1500 字符（排除预览页、错误页）；
- 前两页出现该 DOI，**或**题目的词有 80% 以上出现在前两页。清单里没给题目时，先向 Crossref 取题目再比对；取不到题目时，要求 DOI 出现在 PDF 正文里。

不满足的记为“待确认”，不保存。出版社页面上还会有期刊宣传单、补充材料等别的 PDF，这一步是防止把它们当成论文存下来。

## 保存

**文件夹**：复制为 `作者_年份_题目.pdf`（题录取自 Crossref；取不到时用 DOI 命名），更新 `index.json`，并重新生成 `references.bib`、`references.ris`、`index.csv`。按 DOI 查重，文件还在才算“已有”。

**Zotero**（本地接口 `127.0.0.1:23119`，不联网、不需要密钥）：

- 运行前检查：Zotero 已启动（没启动会自动打开）、允许本机程序访问、当前选中的是“我的文库”或其分类。
- 保存位置：设置里指定了分类就用它（必须存在且不重名）；没指定就用 Zotero 里当前选中的位置。
- 查重：按 DOI（含“其他”字段里的 `DOI:` 行）精确匹配，已有的不重复导入。
- 导入：`saveStandaloneAttachment`（保存副本并触发 Zotero 的识别）→ `updateSession` 归入目标位置 → 等待识别 → 在新增条目中按 SHA-256 找到这份 PDF，核对识别出的 DOI 和所在分类。
- Zotero 的识别是异步的，有时几分钟后才完成；任务结束前会再看一次。仍未识别的记为“已存入 Zotero，待识别”。

“两者都要”时，某一处已有而另一处没有，只补缺的那一处；文件夹里已有 PDF 时直接用它导入 Zotero，不重新下载。

**Zotero 里已有的文献**（Zotero 10 起本地接口可以写入，要用户授权）：

- 两个开关（`settings.json`）：`zotero_fill_pdf`（默认开）条目下没有 PDF 附件（存储的或链接的）就下载，核对后挂到原条目下；`zotero_add_to_collection`（默认关）把原条目加进所选分类，原有分类保留。
- 授权：`POST /api/local/authorize`，Zotero 弹出“本地 API 授权”，用户点“始终允许”得到长期 key（“允许”的 key 只能写一次，不保存）。key 存在 `data\zotero_write.json`；写请求带 `Zotero-API-Key` 和 `Zotero-Server-ID`。界面在第一次存入 Zotero 的下载前问一次（“以后再说”或拒绝后不再自动问），设置里可随时“授权…”，命令行 `litdl zotero-auth`。用户在 Zotero 里“清除写入授权”后，任务开始时发现 key 失效（401），这次不补不加，并清掉 key，下次界面会再问。
- 加分类：读条目（版本号 + 现有分类）→ `PATCH /items/<key>`，`collections` 是完整列表，带 `If-Unmodified-Since-Version`；版本变了（412）就重读再试。
- 补 PDF：`POST /items` 建附件条目（`imported_file`，父条目 = 原条目）→ `POST /items/<key>/file`（md5、大小）→ 把文件 POST 到返回的上传地址 → 再 `POST /items/<key>/file` 登记 → 按 SHA-256 核对 Zotero 存下的文件。中途出错就删掉这个附件条目。文件名用 Zotero 的样式“作者 - 年份 - 题目.pdf”。
- 列表窗口加入一行时也查一次（`gui.existing_worker` / `zotero_todo`）：Zotero 里已有、按开关还要补 PDF 或加分类的，这一行保持“待下载”，说明写开始后要做什么；什么都不用做的才标“已有”。“开始下载”只把“待下载”的行交给任务，所以这一步决定了已有文献会不会被处理（全标成“已有”就什么都不会发生）。打开窗口、保存设置后重查标为“已有”的行（`recheck_existing`）。改这部分时要从界面测一遍，不能只测 `litdl run`。
- 先查“已有”，再看出版社：已有的文献即使出版社不支持或未订阅，也记为“已存在”；还缺 PDF 又下不了的，结果照常（不支持、失败等），说明里写上 Zotero 里已有的条目。

## 下载节奏

每篇实际访问了出版社之后，随机等待一段时间再下一篇，并且每连续若干篇休息几分钟（默认 5–15 秒、每 30 篇休息 3–5 分钟，可在设置里调）。已存在、被跳过的条目不计入。`--no-pace` 可以关闭，不建议。

## 续跑

- 任务按“清单路径 + 工作表 + 筛选条件 + 行号范围 + 数量”识别；同一条命令再次运行即续接，清单新增的行自动并入。
- 已完成、已存在、待识别、待确认、不支持、已跳过、已确认未订阅的条目不再处理；验证未完成、未获取到 PDF、失败、超时的条目重试。
- 下载中被打断：继续等待原来那次下载的结果，不重复提交。导入已提交：只做核实，不再次导入同一个 PDF。
- 同一时间只允许一个下载任务。

## 图形界面与命令行的关系

界面自己不下载：点“开始下载”时写一份清单，后台启动 `litdl run`，然后每秒读取任务记录和浏览器状态来刷新列表。所以 Agent 启动的任务在界面开着时也会显示在界面里；关掉界面下载可以继续，下次打开能看到结果。

## 资源占用

`broker` 把自己和浏览器的优先级降为“低于正常”，I/O 和内存页优先级也调低：电脑空闲时下载速度不变，你自己的程序忙时它们优先。`litdl status` 显示当前占用。

## 排查

- `litdl status`：浏览器所在桌面、窗口是否可见、是否在等待人工、最近任务的统计。
- `litdl doctor`：版本、数据文件夹、设置、网络、浏览器组件、Zotero 连接，以及所有文件的位置。
- 日志：`data\broker\broker.log`（浏览器端，记录每篇 PDF 的来源地址）和 `runs\<run>\state\run.log`（流程端）。
- 浏览器卡住或异常：`litdl stop-browser` 后重新运行同一条命令。

## 安装包

`installer\build.py` 生成，`installer\Setup.cs` 是安装/卸载程序（同一份源码编译两次：带程序包的是安装包，不带的是 `app\uninstall.exe`）。

- **内置运行环境**：一份完整的 CPython（不含 site-packages、测试、IDLE 等），旁边放一个 `python3XX._pth` 文件，让它以“隔离模式”运行：`PYTHONPATH`、`PYTHONHOME`、用户自己的 site-packages 都不起作用，对方电脑上装没装 Python、装了什么都不影响。隔离模式也会忽略 `PYTHONUTF8`，所以程序启动子进程时总是在命令行上加 `-X utf8`。
- 所有 `.py` 预编译为不校验源文件时间的 `.pyc`（压缩包只保留 2 秒精度的文件时间），并去掉了编译机器上的路径；生成前会扫描整个程序文件夹，发现编译机器的用户目录或项目目录就中止。
- **安装**：解压到 `app.new`，确认没问题后替换 `app`；写 `%APPDATA%\LitDownloader\home.txt`；运行 `litdl --version` 自检；用程序自己的 `litdl shortcuts` 建快捷方式；在“已安装的应用”里登记（HKCU，不需要管理员权限）。
- **升级**：先关闭正在运行的本程序（先请浏览器正常退出，仍在运行的再结束），把旧 `app` 改名后删除；改名失败说明文件仍被占用，此时什么都不动并提示。`data`、`runs`、`library`、设置都不碰。
- **卸载**：`uninstall.exe` 先把自己复制到临时文件夹再运行（程序不能删除正在运行的自己），同样先关闭程序、删除 `app`，再删快捷方式和登记；可选删除 `data`、`runs` 和设置。`library`（下载的 PDF）永远不删。
- 命令行参数：`/quiet`、`/dir=<位置>`、`/nodesktop`、`/noshortcuts`、`/noregister`、`/nolaunch`、`/log=<文件>`；卸载 `/quiet /removedata`。
