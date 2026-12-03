"""Build the Windows installer: dist/文献下载工具-<version>-安装包.exe

    python installer/build.py --instsci <InstSci fork: folder, git URL or archive URL>

Run it with a python.org CPython 3.11–3.13 (64-bit). That interpreter's installation is copied as the
bundled runtime (without its site-packages, Scripts, test suite …), the dependencies are installed into
the copy with the versions in constraints.txt, everything is precompiled, checked and zipped, and the
C# compiler that ships with Windows turns installer/Setup.cs plus the zip into one setup program.
Nothing is installed on the build machine.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CSC = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
ICON = REPO / "src" / "litdownloader" / "assets" / "app.ico"

# parts of a CPython installation the program does not need
SKIP_TOP = {"doc", "include", "libs", "scripts", "tools", "news.txt", "__pycache__"}
SKIP_LIB = {"site-packages", "test", "idlelib", "turtledemo", "ensurepip", "__pycache__", "venv", "pydoc_data"}
SKIP_DLL = re.compile(r"^(_test.*|_ctypes_test|xxlimited.*|_xxtestfuzz|_testcapi|_testinternalcapi)\.pyd$|_d\.(pyd|dll)$", re.I)
SKIP_TCL = {"demos"}

# never ship anything that names the build machine's user or folders (extra words: LITDL_PRIVATE_MARKERS=a;b)
PRIVATE = [s for s in os.environ.get("LITDL_PRIVATE_MARKERS", "").split(os.pathsep) if s]


def step(text: str) -> None:
    print(f"\n== {text}", flush=True)


def run(command: list, **kwargs) -> subprocess.CompletedProcess:
    print("   $ " + " ".join(str(c) for c in command[:8]) + (" …" if len(command) > 8 else ""), flush=True)
    completed = subprocess.run([str(c) for c in command], **kwargs)
    if completed.returncode != 0:
        raise SystemExit(f"command failed ({completed.returncode})")
    return completed


def copy_runtime(base: Path, target: Path) -> str:
    dll = next(base.glob("python3??.dll"), None) or next(base.glob("python31?.dll"))
    tag = dll.stem  # python312
    for item in base.iterdir():
        name = item.name.lower()
        if name in SKIP_TOP:
            continue
        if item.is_file():
            shutil.copy2(item, target / item.name)
        elif name == "lib":
            shutil.copytree(item, target / item.name,
                            ignore=lambda d, names: {n for n in names if n.lower() in SKIP_LIB}
                            if Path(d) == item else {n for n in names if n == "__pycache__"})
        elif name == "dlls":
            shutil.copytree(item, target / item.name, ignore=lambda d, names: {n for n in names if SKIP_DLL.search(n)})
        elif name == "tcl":
            shutil.copytree(item, target / item.name, ignore=lambda d, names: {n for n in names if n in SKIP_TCL})
    (target / "Lib" / "site-packages").mkdir()
    # Isolated runtime: sys.path is exactly this list; PYTHONPATH / PYTHONHOME / the user's own
    # site-packages on the target machine cannot interfere. "import site" still reads *.pth files.
    (target / f"{tag}._pth").write_text("DLLs\nLib\nLib\\site-packages\nimport site\n", encoding="ascii")
    return tag


def scrub(site: Path) -> None:
    shutil.rmtree(site / "bin", ignore_errors=True)  # console-script launchers hold absolute paths
    for direct in site.glob("*.dist-info/direct_url.json"):  # would record the build machine's folders
        direct.unlink()
    for cache in site.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)


def privacy_scan(stage: Path) -> list[str]:
    """Files that mention the build machine's home or project folder (any case, \\ or /) or a private word."""
    words = PRIVATE + [str(REPO.parent), str(Path.home())]
    words += [w.replace("\\", "/") for w in words]
    markers = {w.lower().encode(encoding) for w in words for encoding in ("utf-8", "utf-16-le")}
    hits = []
    for path in stage.rglob("*"):
        if path.is_file():
            data = path.read_bytes().lower()
            if any(marker in data for marker in markers):
                hits.append(str(path.relative_to(stage)))
    return hits


def csc(sources: list[Path], out: Path, version: str, resource: Path | None = None) -> None:
    command = [CSC, "/nologo", "/target:winexe", "/platform:anycpu", "/optimize+", "/codepage:65001",
               f"/win32icon:{ICON}", f"/win32manifest:{HERE / 'app.manifest'}",
               "/reference:System.IO.Compression.dll", "/reference:System.IO.Compression.FileSystem.dll",
               "/reference:System.Management.dll", f"/out:{out}"]
    if resource is not None:
        command.append(f"/resource:{resource},payload.zip")
    run(command + sources)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--instsci", required=True, help="the InstSci fork: a folder, a git URL or an archive URL")
    parser.add_argument("--work", default=str(REPO / "build" / "installer"))
    parser.add_argument("--out", default=str(REPO / "dist"))
    args = parser.parse_args()

    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    base = Path(sys.base_prefix)
    if sys.maxsize < 2**32 or not (3, 11) <= sys.version_info[:2] <= (3, 13):
        raise SystemExit("run this with a 64-bit CPython 3.11–3.13")
    if not CSC.exists():
        raise SystemExit(f"C# compiler not found: {CSC}")
    work, out = Path(args.work), Path(args.out)
    stage = work / "app"
    python_dir = stage / "python"
    shutil.rmtree(work, ignore_errors=True)
    python_dir.mkdir(parents=True)
    out.mkdir(parents=True, exist_ok=True)

    step(f"1/7 Python runtime from {base}")
    tag = copy_runtime(base, python_dir)
    site = python_dir / "Lib" / "site-packages"

    step("2/7 dependencies (versions from constraints.txt)")
    run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-compile",
         "--no-warn-script-location", "--target", site, "-c", REPO / "constraints.txt", args.instsci, REPO])
    scrub(site)

    step("3/7 program folder")
    (stage / "litdl.cmd").write_text('@echo off\r\n"%~dp0python\\python.exe" -X utf8 -m litdownloader %*\r\n', encoding="ascii")
    shutil.copy2(REPO / "src" / "litdownloader" / "assets" / "SKILL.md", stage / "SKILL.md")  # for AI agents, next to litdl.cmd
    licenses = stage / "licenses"
    licenses.mkdir()
    shutil.copy2(REPO / "LICENSE", licenses / "LICENSE.txt")
    shutil.copy2(REPO / "NOTICE.md", licenses / "NOTICE.md")
    shutil.copy2(python_dir / "LICENSE.txt", licenses / "Python-LICENSE.txt")
    packages = sorted(p.name.split("-")[0] + " " + p.name.split("-")[1].removesuffix(".dist-info")
                      for p in site.glob("*.dist-info"))
    (licenses / "README.txt").write_text(
        "本程序包含以下第三方组件，各自的许可证文本在 python\\Lib\\site-packages\\<名称>-<版本>.dist-info 中；\n"
        "Python 运行环境的许可证见 Python-LICENSE.txt。\n"
        "PyMuPDF 以 AGPL-3.0 发布，其源代码：https://github.com/pymupdf/PyMuPDF （所用版本见下表）。\n"
        "浏览器组件（CloakBrowser 的 Chromium）不包含在本程序中，第一次使用时从其官方渠道下载。\n\n"
        + "\n".join(packages) + "\n", encoding="utf-8")

    step("4/7 precompile and self-test with the bundled runtime")
    bundled = python_dir / "python.exe"
    # unchecked-hash: the zip keeps file times only to 2 s, timestamp-checked .pyc would all look stale;
    # -s: no build-machine path inside the .pyc files
    subprocess.run([bundled, "-X", "utf8", "-m", "compileall", "-q", "-j", "0", "--invalidation-mode", "unchecked-hash",
                    "-s", str(python_dir), str(python_dir / "Lib")], check=False)
    probe = ("import sys, json, tkinter, sqlite3, ssl, ctypes, litdownloader, instsci, playwright, pymupdf, "
             "cloakbrowser, win32api, pythoncom, win32com.client; from litdownloader import engine, gui, broker; "
             "print(json.dumps({'version': litdownloader.__version__, 'isolated': sys.flags.isolated, "
             "'path': sys.path, 'tk': tkinter.TkVersion}))")
    env = dict(os.environ, PYTHONPATH=r"C:\nonexistent", PYTHONHOME=r"C:\nonexistent", PYTHONUTF8="0")
    result = run([bundled, "-X", "utf8", "-c", probe], capture_output=True, text=True, env=env)
    print("   " + result.stdout.strip())
    if "nonexistent" in result.stdout or f'"version": "{version}"' not in result.stdout:
        raise SystemExit("bundled runtime is not isolated or the program does not import")

    step("5/7 privacy scan and size")
    hits = privacy_scan(stage)
    if hits:
        raise SystemExit("build-machine paths or private markers found in:\n  " + "\n  ".join(hits[:20]))
    files = [p for p in stage.rglob("*") if p.is_file()]
    installed = sum(p.stat().st_size for p in files)
    longest = max(len(str(p.relative_to(stage))) for p in files)
    print(f"   {len(files)} files, {installed / 1048576:.0f} MB, longest relative path {longest} characters")

    step("6/7 uninstaller and payload")
    info = work / "BuildInfo.cs"
    numeric = ".".join((re.findall(r"\d+", version) + ["0"] * 4)[:4])
    info.write_text(
        "using System.Reflection;\n"
        f'[assembly: AssemblyTitle("文献下载工具 安装程序")]\n[assembly: AssemblyProduct("文献下载工具 LitDownloader")]\n'
        '[assembly: AssemblyDescription("文献下载工具安装程序")]\n[assembly: AssemblyCompany("LitDownloader")]\n'
        '[assembly: AssemblyCopyright("MIT License")]\n'
        f'[assembly: AssemblyVersion("{numeric}")]\n[assembly: AssemblyFileVersion("{numeric}")]\n'
        f'[assembly: AssemblyInformationalVersion("{version}")]\n'
        "namespace LitDownloaderSetup { static class BuildInfo {\n"
        f'    public const string Version = "{version}";\n    public const long InstalledBytes = {installed + 200_000}L;\n'
        f'    public const int LongestPath = {longest};\n'
        "} }\n", encoding="utf-8-sig")
    csc([HERE / "Setup.cs", info], stage / "uninstall.exe", version)
    payload = work / "payload.zip"
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(p for p in stage.rglob("*") if p.is_file()):
            archive.write(path, path.relative_to(stage).as_posix())
    print(f"   payload {payload.stat().st_size / 1048576:.0f} MB")

    step("7/7 setup program")
    target = out / f"文献下载工具-{version}-安装包.exe"
    plain = work / "setup.exe"  # csc gets an ASCII path; the Chinese name is given afterwards
    csc([HERE / "Setup.cs", info], plain, version, resource=payload)
    shutil.copy2(plain, target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    (out / f"{target.name}.sha256.txt").write_text(f"{digest}  {target.name}\n", encoding="utf-8")
    print(f"\n{target}\n{target.stat().st_size / 1048576:.0f} MB  sha256 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
