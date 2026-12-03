# 开发工具

都在“工作区”布局下使用：本仓库旁边有 `instsci-fork\`（InstSci 分支）和 `_dev\`（开发环境，不进仓库）。
Python 脚本用 `<工作区>\_dev\venv\Scripts\python.exe` 运行。

| 工具 | 用途 |
| --- | --- |
| `setup-dev.ps1` | 建立开发环境 `<工作区>\_dev\venv`：InstSci 分支和本项目都以可编辑方式安装，依赖版本按 `constraints.txt`，带 pytest |
| `screenshots.py <输出文件夹> [first]` | 截取主窗口、设置各页、帮助、对话框（加 `first` 截首次设置向导），用于 README 和使用说明；路径显示为 `C:\Users\you\LitDownloader` |
| `installer_screenshot.py [输出.png]` | 打开 `dist\` 里当前版本的安装包，截取窗口后取消，不安装任何东西 |
| `alert_check.py [输出文件夹]` | 人机验证提示卡片：三种样式能否显示、结束后能否自动关闭；给了输出文件夹就同时截图 |
| `make-manual-pdf.ps1 -Out <pdf>` | 用 Edge 无头模式把 `docs\manual.html` 打印成 PDF（发给测试的人的使用说明） |
| `proxy_check.py <浏览器组件文件夹>` | 三种代理设置下，下载浏览器的连接实际去了哪里 |
| `gui_e2e.py --institution <学校>` | 驱动真实窗口完整下载一篇（开放获取），检查界面流程 |

截图类工具会在屏幕上短暂弹出窗口（出现在鼠标所在的显示器上；多显示器、缩放比例不同时，截图尺寸会不同）。
跨进程截取 Tk 窗口可能让那个窗口的事件循环停一会儿，验证“自动关闭”之类的行为时不要同时截图。

制作安装包见仓库根目录 README 的“开发”一节：`python installer\build.py --instsci <工作区>\instsci-fork`。
在另一台电脑上测试安装包：`installer\litdl-test.ps1`，步骤写在工作区 `安装包\测试说明.md`。
