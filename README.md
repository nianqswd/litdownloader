# 文献下载工具 LitDownloader

输入 DOI 或文献题目，用**你所在学校/机构的订阅权限**把 PDF 下载下来，存进文件夹（自动命名并生成题录文件）和/或 Zotero。
Windows 图形界面 + 命令行，也可以交给 AI Agent 调用。

> 该工作主要由Claude完成。下载核心基于 [InstSci](https://github.com/Rimagination/instsci)，感谢 InstSci 的作者和贡献者（见[致谢](#致谢)）。

![主窗口](docs/images/main.png)

## 它能做什么

- **粘贴就能下**：DOI、DOI 链接、文献题目、整条参考文献都可以，一行一篇，可以混着贴。题目会先在 Crossref 上找 DOI；拿不准时列出候选让你选，不会乱猜。
- **批量清单**：Excel / CSV / TXT 清单一条命令跑完，中途断了重新运行会从断点继续，已完成的不重复下载。
- **保存方式三选一**：
  - 只存到文件夹：PDF 命名为 `作者_年份_题目.pdf`，同时生成 `references.bib`、`references.ris`、`index.csv`，EndNote、NoteExpress、JabRef 等都能导入；
  - 存入 Zotero：由 Zotero 自己识别生成条目，不需要账号或密钥；
  - 两者都要。
- **需要你动手时会明确提醒**：出版社要求人机验证或学校登录时，下载用的浏览器会切到最前并弹出提示；你完成后自动继续。
- **不重复、不误存**：文件夹或 Zotero 里已有的文献直接跳过（Zotero 里的条目缺 PDF 时，下载后补到原条目下）；下载到的 PDF 会核对 DOI 和题目，对不上的不入库。
- **默认带下载间隔**，降低被出版社限制的风险；一篇处理太久（默认 5 分钟）会先跳过，之后可重试。
- **网络可选**：下载浏览器默认直接连接出版社（不走系统代理），也可以改成跟随系统代理或使用指定的代理；下载浏览器组件、按题目查 DOI 另外设置，默认“自动”（有系统代理就走代理，连不上再直连）。
- **也能交给 AI 助手**：Claude Code 等 AI 助手可以用命令行替你下载，程序里“帮助 → 让 AI 助手调用”有说明。

支持的出版社（由下载核心 InstSci 决定）：ACM、ACS、AIP Publishing、AMS、Annual Reviews、APS、Copernicus、Elsevier、Frontiers、IEEE、IOP、MDPI、Oxford Academic、PLOS、PNAS、Royal Society Publishing、RSC、Science、Springer Nature、Wiley、World Scientific。
其中订阅内容需要你的学校已购买，并且学校支持通过出版社页面上的“机构登录”（国内多为 CARSI）访问。

## 使用前请先读

1. 只用于下载你所在机构**有权访问**的文献，登录时用你自己的账号。本工具不提供、也不绕过任何访问权限。
2. 多数出版社的协议**禁止系统性批量下载**。请控制数量、保留默认的下载间隔。使用不当造成的后果（例如学校的 IP 被出版社限制）由使用者自己承担。
3. 本工具**不会**绕过验证码或访问限制，遇到时由你本人在浏览器里完成。

## 安装

需要 Windows 10 / 11（64 位）。

### 方式一：安装包（推荐）

1. 在 [Releases 页面](https://github.com/nianqswd/litdownloader/releases/latest) 下载安装包 `LitDownloader-<版本>-setup.exe`（约 110 MB）；同一页还有使用说明 `LitDownloader-manual.pdf`。
2. 双击运行，选择安装位置（默认即可），点“安装”。几秒钟装完，**不需要管理员权限，也不需要事先安装 Python**。
   程序还要下载约 540 MB 的浏览器组件（只一次，完成首次设置后在后台下载）；想把它放到别的磁盘，安装时勾选“把浏览器组件放到别的位置”（装好后也能在“设置 → 浏览器组件”里改）。

![安装程序](docs/images/installer.png)

装好后开始菜单和桌面会出现“文献下载工具”。以后有新版本，直接运行新的安装包即可升级，设置、登录状态和下载的文献都会保留。
卸载：Windows 设置 → 应用 → 已安装的应用 → “文献下载工具” → 卸载（会问你是否连缓存一起删除；下载的文献不会删）。

> 安装包没有数字签名，从网上下载后第一次运行时，Windows 可能提示“Windows 已保护你的电脑”。点“更多信息” → “仍要运行”即可。
> 不放心的话可以核对同目录 `.sha256.txt` 里的校验值，或者用下面的方式二从源码安装。

### 方式二：用 pip（熟悉命令行的用户）

需要 Python 3.11–3.13（推荐 3.12）。

```powershell
git clone https://github.com/nianqswd/litdownloader
cd litdownloader
py -3.12 -m venv .venv
.venv\Scripts\pip install -c constraints.txt https://github.com/nianqswd/instsci/archive/refs/tags/litdownloader-3.zip .
.venv\Scripts\litdl shortcuts     # 可选：创建桌面和开始菜单快捷方式
.venv\Scripts\litdl gui
```

下载核心用的是 InstSci 的一个修改版分支 [nianqswd/instsci](https://github.com/nianqswd/instsci/tree/litdownloader)（上面命令里的第一个地址），请不要换成上游的原版，两者接口不完全相同。

## 第一次使用

打开“文献下载工具”，首次会出现设置向导：

![首次设置](docs/images/wizard.png)

1. **学校 / 机构**：填全称，要和出版社登录页上选学校时显示的名字一致（例如“某某大学”）。
2. **保存到哪里**：文件夹、Zotero，或两者都要。
3. **下载节奏**：保持默认即可。
4. 阅读并勾选使用须知，保存。

然后粘贴 DOI 或题目 → **加入列表** → **开始下载**。

- 浏览器组件（约 540 MB，只下载一次）在首次设置后自动在后台下载，进度显示在状态栏；中断了会从中断处继续。网络不好时可以在别处下载好再导入（“设置 → 浏览器组件”）。
- 第一次访问某个出版社时，浏览器会打开学校的登录页，**请你本人登录**。登录状态会保存下来，之后一般不用再登。
- 出现人机验证时，浏览器会切到最前并弹出提示，点完验证后自动继续。

设置完成后会自动打开“快速上手”；随时可以点“帮助”（或按 F1）。所有设置都在“设置”里：

| 页 | 内容 |
| --- | --- |
| 基本 | 学校 / 机构、下载节奏、一篇超过多久先跳过、下载完是否关闭浏览器 |
| 保存位置 | 只存文件夹 / 存入 Zotero / 两者都要，文件夹位置，Zotero 分类 |
| 网络 | 下载浏览器：不使用代理（默认）/ 跟随系统代理 / 使用指定的代理。下载浏览器组件、查 DOI：自动（默认）/ 跟随系统代理 / 不使用代理 / 指定代理。测试连接和组件下载速度 |
| 出版社 | 学校没订阅的出版社，勾选后自动跳过 |
| 浏览器组件 | 是否就绪、下载进度；现在下载 / 停止（可续传）；导入在别处下载好的组件；更改存放位置 |
| 文件位置 | 下载的文献、任务记录和报告、日志、浏览器组件、登录状态、设置文件各在哪里 |
| 关于 | 版本号、更新记录、复制版本信息（反馈问题时用） |

## 连接 Zotero

不需要账号、密钥或插件，只要满足三件事：

1. 电脑上装了 [Zotero](https://www.zotero.org/) 7 或更新的版本，并且开着；
2. Zotero 里 **编辑 → 设置 → 高级** 勾选了“允许此计算机上的其他应用程序与 Zotero 通信”；
3. Zotero 左侧选中的是“我的文库”或其中的某个分类（不能是群组文库）。

在设置里点 **检查 Zotero 连接**，程序会逐项检测，哪一项没通过就告诉你怎么改：

![检查 Zotero 连接](docs/images/zotero-check.png)

文献默认保存到 **Zotero 里当前选中的位置**；也可以在设置里指定一个固定的分类。命令行里用 `litdl zotero` 做同样的检查。

Zotero 里已经有的文献不会重复下载。用 Zotero 10 或更新的版本时，还可以：条目下没有 PDF 的，下载后把 PDF 补到原有条目下（默认打开）；已有的文献也加进你选的分类（默认关闭）。这两项要 Zotero 允许本工具修改文库：第一次用时 Zotero 会弹出“本地 API 授权”窗口，点“始终允许”即可（命令行：`litdl zotero-auth`）。

换一台电脑时，在那台电脑上装好 Zotero 和本工具，重复上面三步即可；Zotero 自己的同步会把文库带过去。

## 命令行

命令为 `litdl`。用安装包安装时它在安装位置的 `app\litdl.cmd`（默认 `%USERPROFILE%\LitDownloader\app\litdl.cmd`）；用 pip 安装时在虚拟环境的 `Scripts` 里。

```powershell
litdl setup --institution "某某大学" --store folder --accept   # 首次设置（也可在界面里做）
litdl get 10.1016/j.compstruct.2016.02.084 "A review of research on robot machining chatter"
litdl run --input 清单.xlsx          # Excel / CSV / TXT 清单；重新运行同一命令即续跑
litdl plan --input 清单.xlsx         # 只预览，不下载
litdl resolve "某篇文献的题目"        # 只查 DOI
litdl status                         # 进度
litdl stop                           # 平稳停止（进度保留）
litdl skip                           # 跳过正在下载的这一篇
litdl skip-publisher wiley           # 记住某出版社学校没买，以后自动跳过
litdl zotero                         # 检查 Zotero 连接
litdl doctor                         # 环境自检，列出所有文件位置
litdl skill                          # 写给 AI 助手的说明
litdl setup --proxy system           # 下载浏览器跟随系统代理（默认 direct 不用代理；或给地址 127.0.0.1:7890）
litdl setup --component-proxy direct # 下载浏览器组件、查 DOI 的联网方式（默认 auto；system / direct / 地址）
litdl setup --skip-after 10          # 一篇超过 10 分钟先跳过（0 = 不限时）
litdl setup --browser-dir D:\LitDownloader-browser   # 浏览器组件换位置（已下载的会移过去）
litdl browser                        # 浏览器组件是否就绪；browser download 现在下载（可续传），browser stop 停止
litdl browser import 文件.zip        # 导入在别处下载好的组件压缩包（校验官方签名）或组件文件夹
```

- `--store folder|zotero|both` 可临时改变本次的保存方式，`--collection "分类名"` 临时指定 Zotero 分类。
- 清单：Excel 默认读名为“待下载”的工作表（没有则第一个），需要有 DOI 列；TXT 每行一篇。`--filter 列名=文字`、`--rows 2-60`、`--limit 10` 可以只处理一部分。

## 交给 AI Agent 调用

[`SKILL.md`](src/litdownloader/assets/SKILL.md) 是写给 Agent 的说明：用哪条命令、看到什么输出该怎么做、不该做什么。用安装包安装的，同一份说明在安装位置的 `app\SKILL.md`；`litdl skill` 也会显示它。

最简单的用法：在程序里点“帮助 → 让 AI 助手调用 → 复制给 AI 的话”，粘贴给 AI 助手，再写上要下载的文献。想让 Claude Code 以后都会用，把这个文件复制成 `~/.claude/skills/litdownloader/SKILL.md`。

Agent 在后台、沙箱，甚至 Windows 服务会话（会话 0，例如经 SSH）里运行命令时，下载浏览器和进度窗口仍然会出现在你登录着的桌面上；需要验证或登录时照常提醒你。

> 数据文件夹请不要放在 AppData 下。在 Claude 桌面版这类应用商店（MSIX）应用里运行的 Agent，写进 AppData 的文件会被 Windows 重定向到该应用的私有目录，下载的 PDF 你在资源管理器里会看不到。默认位置已经避开了这个问题；`litdl doctor` 发现被重定向时会提示。

## 数据放在哪

全部在一个文件夹里（安装包装在哪里就是哪里，默认 `C:\Users\你的用户名\LitDownloader`），别处不留东西：

| 位置 | 内容 |
| --- | --- |
| `library\` | 下载的 PDF 和题录文件（“只存文件夹”时的默认位置，可在设置里改） |
| `runs\` | 每次任务的记录和报告 |
| `data\` | 浏览器组件（可移到别处）、学校登录状态、缓存、日志（`data\broker\broker.log`） |
| `settings.json` | 设置 |
| `app\` | 程序本体（安装包安装时；升级时只替换这个文件夹） |

程序里“设置 → 文件位置”列出了这些位置，可以直接打开。想换数据文件夹：`litdl setup --data-home D:\某个文件夹`。`data\` 里有你的登录状态，不要发给别人。

用 pip 安装的，卸载时删除上面的文件夹、`%APPDATA%\LitDownloader` 和“文献下载工具”快捷方式即可。

## 常见问题

**浏览器一直停在“请稍候…”或 “Are you a robot?”** 这是出版社的人机验证，在浏览器里点一下验证即可。每次浏览器重新启动后的头一两篇比较容易遇到，属于网站规则。

**结果是“学校未订阅该期刊”** 学校登录成功了，但出版社仍然不给全文，说明这本期刊不在学校的订阅范围内。

**整个出版社学校都没买** 运行 `litdl skip-publisher 出版社名`，或在界面“设置 → 出版社”里勾选，以后自动跳过。

**结果是“超时，已先跳过”** 这篇处理太久仍没下载成功，程序先跳过了它。点“重试未成功的”再试；时长在“设置 → 基本”里改。

**出版社页面打不开** 下载浏览器默认不走系统代理。网络必须经代理才能访问时，在“设置 → 网络”里改成“跟随系统代理”。

**浏览器组件下载很慢或失败** 在“设置 → 网络”里点“测试”看各种联网方式的速度，把“下载浏览器组件、按题目查 DOI 时怎样联网”改成快的那种；“设置 → 浏览器组件”里可以停止、续传，或者导入在别处下载好的 `cloakbrowser-windows-x64.zip`（页面上有下载地址和步骤）。

**Zotero 里显示“待识别”** PDF 已经存进 Zotero，但 Zotero 没能自动识别出题录。可以在 Zotero 里右键该 PDF →“重新抓取元数据”，或手动补充。

**中文文献按题目搜不到** 题目检索用的是 Crossref，中文期刊大多不在其中，请直接提供 DOI。

更多细节见 [docs/how-it-works.md](docs/how-it-works.md)。

## 开发

把本仓库和 InstSci 分支并排放在同一个文件夹里（`litdownloader\`、`instsci-fork\`），然后：

```powershell
git clone https://github.com/nianqswd/litdownloader
git clone -b litdownloader https://github.com/nianqswd/instsci instsci-fork
cd litdownloader
powershell -ExecutionPolicy Bypass -File tools\setup-dev.ps1     # 建立 ..\_dev\venv，两个包都以可编辑方式安装
..\_dev\venv\Scripts\python -m pytest
```

测试只覆盖不需要浏览器的部分（清单解析、题目匹配、文件夹题录、PDF 核对、设置、提醒卡片、浏览器组件的下载/续传/校验/导入，用本机的假服务器）。截图、使用说明 PDF、代理检查等开发工具见 [tools/README.md](tools/README.md)。
每次发布都要提高版本号：`src/litdownloader/common.py` 的 `VERSION`、`pyproject.toml`，并在 `src/litdownloader/assets/CHANGELOG.md` 顶部写更新说明（测试会检查三处一致）。

制作安装包（用 python.org 的 64 位 Python 3.11–3.13 运行；只用到 Windows 自带的 C# 编译器，不需要另装软件）：

```powershell
python installer\build.py --instsci <InstSci 分支的文件夹或下载地址>
```

它会把运行它的那个 Python 复制一份作为内置运行环境（不含 site-packages 等），按 `constraints.txt` 装好依赖、预编译、自检、检查有没有混进本机路径，再生成 `dist\文献下载工具-<版本>-安装包.exe`。安装程序的源码是 `installer\Setup.cs`。

## 致谢

- **[InstSci](https://github.com/Rimagination/instsci)**：本工具的下载核心。查找开放获取全文、通过学校/机构登录（CARSI、WebVPN、EZproxy 等）访问出版社、各出版社的 PDF 下载流程，都是 InstSci 的成果；本工具是在它的基础上加了图形界面、批量清单、题录文件、Zotero 存储和安装包。我们用的是它的修改版分支 [nianqswd/instsci](https://github.com/nianqswd/instsci/tree/litdownloader)，改了哪些见那个仓库的说明。衷心感谢 InstSci 的作者和贡献者。
- **[CloakBrowser](https://github.com/CloakHQ/CloakBrowser)**：下载用的浏览器。
- 该工作主要由Claude完成。

## 许可

本项目代码以 [MIT](LICENSE) 许可证发布；InstSci 同样是 MIT 许可证。完整的第三方组件清单和各自的许可证见 [NOTICE.md](NOTICE.md)。
