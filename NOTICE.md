# 第三方组件与致谢

文献下载工具（LitDownloader）自身的代码以 MIT 许可证发布（见 [LICENSE](LICENSE)）。它依赖下列项目，这些项目各有自己的许可证。
源码仓库不包含它们的代码；**Windows 安装包里包含了它们**（以及一份 CPython 运行环境），各自的许可证文本随安装包一起提供，
见安装位置的 `app\licenses\` 和 `app\python\Lib\site-packages\<名称>-<版本>.dist-info\`。

| 组件 | 用途 | 许可证 |
| --- | --- | --- |
| [InstSci](https://github.com/Rimagination/instsci) | 下载核心：出版社页面流程、机构登录、PDF 获取。LitDownloader 使用它的一个修改版分支（见 README “安装”） | MIT |
| [CloakBrowser](https://github.com/CloakHQ/CloakBrowser)（Python 包） | 启动下载用的浏览器 | MIT |
| CloakBrowser 的 Chromium 程序 | 下载用的浏览器本体。**不随本项目分发**：安装后由本程序从 CloakBrowser 官方的下载地址下载到你的电脑，并核对官方签名；使用条款以 CloakBrowser 官方为准 | 专有，免费使用 |
| [Playwright](https://github.com/microsoft/playwright-python) | 浏览器自动化 | Apache-2.0 |
| [PyMuPDF](https://github.com/pymupdf/PyMuPDF) | 检查下载到的 PDF（页数、正文、DOI） | AGPL-3.0（或商业许可） |
| [Crossref REST API](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) | 按题目查 DOI、取题录信息 | 公开接口 |
| [Zotero](https://www.zotero.org/) 本地接口 | 可选：把 PDF 存入 Zotero | Zotero 为 AGPL-3.0；本项目只调用它在本机开放的接口 |
| [CPython](https://www.python.org/) | 安装包内置的运行环境（含 Tcl/Tk、OpenSSL 等，见其 LICENSE.txt） | PSF License 及其中列出的各组件许可证 |
| 其他 Python 依赖（requests、lxml、cryptography、pydantic、mcp 等） | InstSci 的依赖，随安装包一起分发 | 各自的开源许可证（MIT / BSD / Apache-2.0 等） |

说明：

- PyMuPDF 采用 AGPL-3.0。安装包原样包含 PyMuPDF（未修改），其对应源代码见 https://github.com/pymupdf/PyMuPDF
  （版本见安装位置 `app\licenses\README.txt`）；文献下载工具本身的全部源代码在本仓库公开。转发安装包的人同样需要遵守 AGPL-3.0。
- InstSci 的版权归 InstSci contributors 所有；LitDownloader 所用分支里的修改同样以 MIT 发布。

感谢以上项目的作者。
