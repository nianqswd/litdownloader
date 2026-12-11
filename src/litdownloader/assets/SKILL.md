---
name: litdownloader
description: 用 LitDownloader（文献下载工具）把用户给的 DOI、文献题目或文献清单（Excel/CSV/TXT）通过用户所在机构的权限下载下来，存入文件夹和/或 Zotero：一条命令完成“题目找 DOI → 查重 → 机构浏览器下载 → PDF 核对 → 保存 → 清理”。用于执行、继续或重试文献下载；只讨论或预览时用 plan / resolve，不下载。
---

# 文献下载（LitDownloader）

整条流程是一个命令。**Agent 只需运行命令、转告需要人工的提示、汇报结果**，不要自己拼装下载、导入、清理步骤，也不要自己启动浏览器——程序已处理。

命令是 `litdl`（下文写作 `litdl`）。用安装包安装时它不在 PATH 上，先这样找到它：

```powershell
$loc = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\LitDownloader' -ErrorAction SilentlyContinue).InstallLocation
if (-not $loc) { $loc = Get-Content "$env:APPDATA\LitDownloader\home.txt" -ErrorAction SilentlyContinue | Select-Object -First 1 }
if (-not $loc -or -not (Test-Path (Join-Path $loc 'app\litdl.cmd'))) { $loc = "$env:USERPROFILE\LitDownloader" }
$litdl = Join-Path $loc 'app\litdl.cmd'     # 之后用 & $litdl get … ；用 pip 安装的直接用 litdl
```

## 1. 选哪条命令

| 用户给的是 | 命令 |
| --- | --- |
| 几个 DOI、DOI 链接、题目或整条参考文献 | `litdl get "10.1016/xxxx" "某篇文献的完整题目" …`（每条一个参数，题目加引号） |
| 一个清单文件，或只含一个清单的文件夹 | `litdl run --input "清单路径"` |
| 只想知道题目对应哪个 DOI，不下载 | `litdl resolve "题目" …` |
| 只预览清单，不下载 | `litdl plan --input …` |
| “打开下载器/界面” | `litdl gui`（可带条目：`litdl gui "10.1016/xxxx" "题目"`；加 `--start` 直接开始） |

`get` 的规则：
- 含 DOI 的直接下载；题目先在 Crossref 上查 DOI（每条几秒）。
- 题目几乎完全一致才自动采用，输出 `[题目匹配]`。
- 输出 `[需要确认]` 时**不要替用户选**：把列出的候选（DOI、题目、期刊、年）转告用户，等用户选定后用那个 DOI 再运行 `get`。`[未找到]` 也如实转告（中文文献基本查不到）。
- 题目里有引号、`&`、`%` 等特殊字符时，把条目写进一个文本文件（每行一条），用 `litdl get --file "文件路径"`。

`run --input` 的规则：
- 支持 .xlsx/.csv/.tsv/.txt。Excel 默认读工作表“待下载”（没有则第一个），其他表用 `--sheet 表名`。
- .txt 每行一篇，行内任何位置的 DOI 都能识别；没有 DOI 的行计为“缺少 DOI”（要按题目下载请改用 `get --file`）。
- 只处理部分行：`--filter 列名=包含的文字`（可重复；`列名!=文字` 为排除）、`--rows 2-60`、`--limit 10`。
- 文件夹里有多个清单时程序会停止并列出文件：问用户用哪个，再把 `--input` 改成那个文件的完整路径。

保存到哪里由用户的设置决定（文件夹 / Zotero / 两者）。用户明确要求时才加 `--store folder|zotero|both` 或 `--collection "Zotero 分类名"`。

## 2. 首次设置

输出 `[停止] 还没有完成首次设置` 时：**不要替用户同意使用须知**。把须知和需要的信息（学校全称、保存方式）转告用户，用户确认后再运行输出里给出的 `litdl setup … --accept`，或请用户打开界面按向导完成。

## 3. 运行期间 Agent 要做的事

| 输出 | Agent 的动作 |
| --- | --- |
| `[浏览器组件] 需要先下载浏览器组件` / `[浏览器组件] 已下载 …` | 告诉用户正在下载浏览器组件（约 540 MB，只一次），转告进度和速度，继续等待 |
| `[浏览器组件] 下载很慢…` | 转告用户：可以在“设置 → 网络”里换“下载浏览器组件”的联网方式，或在别处下载后导入（见第 5 节 `litdl browser`）。不要自己改设置 |
| `[停止] 浏览器组件下载失败…` | 把原因转告用户；用户同意换一种联网方式后，运行 `litdl browser download --proxy system`（或 `direct` / 代理地址），成功后原样重新运行原命令。已下载的部分会保留 |
| `[浏览器] … 用户桌面（WinSta0\Default…），窗口已显示` | 这就是“浏览器在桌面可见”的确认，无需再做其他检查 |
| `[环境] … Windows 服务会话（会话 0）…` | 正常：你在后台服务会话里运行（例如通过 SSH），程序会借助任务计划程序把浏览器打开到用户登录的桌面。不要自己去启动浏览器 |
| `[停止] 无法在用户桌面启动浏览器 … 会话 0 …` | 把这段提示转告用户：请他确认用同一个 Windows 账户登录着这台电脑的桌面（本机或远程桌面）；或者让他在桌面上打开“文献下载工具”窗口下载一篇。然后原样重新运行同一命令 |
| `[进度窗口] …` | 用户桌面上已有进度显示。不需要你再开窗口；用户明确不要时加 `--no-window` |
| `[需要人工] … 要求人机验证/机构登录` | 告诉用户：浏览器已切到最前并弹出置顶提示框，请在浏览器里完成验证或登录。然后**继续等待命令**，不要中断、不要重启 |
| `[继续] 人工处理完成` | 无需操作 |
| `[可能卡住] …` | 把这行转告用户，问是要在浏览器里处理，还是跳过（见下行） |
| `[超时] 本篇已处理 N 分钟仍未下载成功，先跳过` | 正常：程序按用户的设置自动跳过了这篇、继续下一篇（结果为“超时，已先跳过”）。不用干预；汇报时列出来，告诉用户可以稍后重试 |
| 用户说“这个出版社没买/跳过” | **另开一个终端**运行 `litdl skip-publisher <出版社>`（如 `wiley`；会记住）；只跳过当前这一篇用 `litdl skip`。正在运行的命令不要停，它会自动继续下一篇 |
| 用户说“先停下” | 另开一个终端运行 `litdl stop`：当前这篇中止并保留为未处理，任务保存进度后结束 |
| `[节奏] … 休息 N 分` | 正常的下载间隔，继续等待，不要加 `--no-pace` 绕过（除非用户明确要求） |
| `[停止] …` | 按提示处理（如打开 Zotero、选中“我的文库”），然后**原样重新运行同一命令** |
| 退出码 3：已有任务在运行 | 不要再启动；运行 `litdl status` 查看进度，等它结束 |

- 每篇约 1–3 分钟；人工验证最多等 15 分钟。一篇处理超过用户设置的时长（默认 5 分钟，等人工验证的时间不算）会自动先跳过。命令可能运行很久，属正常。
- 网络分两项：
  - 下载浏览器（访问出版社和学校）：新安装默认不走系统代理（直连）。用户说出版社页面打不开，而他的网络必须经代理才能上外网时，建议在“设置 → 网络”里改成“跟随系统代理”，或经用户同意后运行 `litdl setup --proxy system`（也可以给代理地址，如 `127.0.0.1:7890`；`direct` 改回直连）。下一篇起生效。
  - 下载浏览器组件、按题目查 DOI：默认 `auto`（Windows 设置了代理就走代理，不行再直连）。经用户同意可改：`litdl setup --component-proxy auto|system|direct|<地址>`。
- `run` 被终端超时、关闭或中断后：**原样重新运行同一命令**，会自动续接（已完成的跳过，未完成和失败的重试，不会重复保存）。`get` 被打断时，输出末尾会给出续跑用的 `run --input …` 命令。

## 4. 汇报

命令结束时打印“结果汇总”和报告路径（`runs\<run>\state\report.md`）。把汇总转述给用户：完成数、已存在、待确认/待识别、未获取到 PDF、不支持的出版社、缺少 DOI 的行、`get` 中未下载的题目，以及报告路径。

结果含义：完成＝PDF 已核对并保存到用户设置的位置；已存在＝文件夹/Zotero 里已有该 DOI，未重复下载（按用户设置，可能已加进所选分类）；Zotero 里已有条目但没有 PDF 的，按设置会下载后补到原条目下，结果为完成；已存入 Zotero 待识别＝PDF 已存入但 Zotero 未生成题录条目；待确认＝PDF 未通过核对或识别出的 DOI 不一致，需用户查看；学校未订阅该期刊（已确认）＝学校登录有效但出版社仍拒绝；未获取到 PDF＝原因不确定，可重试；超时，已先跳过＝处理太久被自动跳过，可重试。

重新运行同一命令只会重试“验证/登录未完成、未获取到 PDF、失败、超时”和未处理的条目；“已手动跳过”“未订阅的出版社”“学校未订阅该期刊（已确认）”不会自动重试。汇报时不要说成会重试。

文件在哪：`litdl doctor` 的“文件位置”一节列出下载的文献、任务记录和报告（`runs\<run>\state\run.log` / `report.md`）、程序日志（`data\broker\broker.log`）、浏览器组件、设置文件等。用户问文件在哪时照此回答，不要猜。

## 5. 其他命令

```powershell
litdl status            # 浏览器与最近任务进度
litdl skip              # 跳过正在下载的这一篇
litdl skip-publisher wiley   # 记住某出版社未订阅（unskip-publisher 撤销）
litdl stop              # 平稳停止当前任务（进度保留）
litdl show-browser      # 把下载浏览器切到最前
litdl stop-browser      # 立即关闭下载浏览器
litdl zotero            # 检查 Zotero 连接，逐项给出要做的事；也显示“已有文献补 PDF / 加分类”的开关和授权状态
litdl zotero-auth       # 请 Zotero 允许本工具修改文库（Zotero 10+）：Zotero 弹窗，必须由用户本人点“始终允许”
litdl clean             # 关闭浏览器并清掉临时内容（保留登录资料与任务记录）
litdl doctor            # 环境自检，并列出所有文件的位置
litdl skill             # 显示本说明（litdl skill --path 只显示文件位置）
litdl --version         # 版本号
litdl browser           # 浏览器组件（约 540 MB）：是否就绪、需要的版本、下载用哪种联网方式
litdl browser download  # 现在就下载浏览器组件（中断后再运行会从中断处继续）；--proxy auto|system|direct|<地址> 只管这一次
litdl browser import "<cloakbrowser-windows-x64.zip 或文件夹>"   # 导入用户在别处下载好的组件（压缩包会校验签名）
litdl browser stop      # 停止正在进行的组件下载（已下载的部分保留）
litdl setup --proxy direct|system|<地址>   # 下载浏览器的网络（需用户同意）
litdl setup --component-proxy auto|system|direct|<地址>   # 下载组件、查 DOI 的网络（需用户同意）
litdl setup --skip-after 10                # 单篇超过 10 分钟先跳过；0＝不限时（需用户同意）
litdl setup --fill-pdf on|off             # Zotero 里已有但没有 PDF 的：下载后补到原条目下（默认 on；需用户同意）
litdl setup --add-to-collection on|off    # Zotero 里已有的也加进所选分类（默认 off；需用户同意）
```

## 6. 不要做的事

- 不要尝试自动完成验证码，不要替用户输入学校账号密码；这些由用户在浏览器中完成。
- 不要替用户同意使用须知，不要为了加快而关闭下载间隔。
- 不要自己调用 InstSci 命令、不要另开 CloakBrowser；这会造成会话冲突。
- 不要手动删除数据文件夹里的 `data`、`runs` 或 Zotero storage；临时文件由程序自行清理。
- 题目匹配不确定时不要猜 DOI。
- 不要改动用户的清单文件、已有 Zotero 条目或已下载的 PDF。程序按用户设置给已有条目补 PDF、加分类，你不要用别的办法去改；日志里出现“未获 Zotero 授权”时，告诉用户在“设置 → 保存位置”点“授权…”（或运行 `litdl zotero-auth`），由用户在 Zotero 的窗口里点“始终允许”。
