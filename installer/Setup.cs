// 文献下载工具 (LitDownloader) installer and uninstaller.
//
// One source, two programs (built by installer/build.py with the C# compiler that ships with Windows):
//   setup exe     = this code + the embedded resource "payload.zip" (the program folder: Python runtime,
//                   dependencies, LitDownloader itself) -> installs or upgrades
//   uninstall.exe = this code without the payload, placed in <install folder>\app -> uninstalls
//
// Per-user install, no administrator rights:
//   <root>\app                program (replaced on upgrade)
//   <root>\data, runs, library, settings.json   created by the program itself (kept on upgrade)
//   %APPDATA%\LitDownloader\home.txt            tells the program that <root> is its data folder
//   Start menu / desktop shortcut "文献下载工具", entry in "Installed apps" (HKCU)
//
// Command line (both programs):
//   /quiet  /dir=<root>  /browserdir=<folder>  /nodesktop  /noshortcuts  /noregister  /nolaunch  /log=<file>
//   (/browserdir: where the ~540 MB browser component goes; default <root>\data\browser)
//   /uninstall  /removedata (uninstall: also delete data, runs and settings; library is never deleted)
//
// Written for the C# 5 compiler in %WINDIR%\Microsoft.NET\Framework64\v4.0.30319 (.NET Framework 4.5+).
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Management;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

namespace LitDownloaderSetup
{
    static class Product
    {
        public const string Name = "文献下载工具";
        public const string FolderName = "LitDownloader";
        public const string Shortcut = "文献下载工具.lnk";
        public const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\LitDownloader";
        public const string Module = "litdownloader";
        public const long BrowserBytes = 560L * 1024 * 1024;
    }

    class Options
    {
        public bool Quiet, Uninstall, NoDesktop, NoShortcuts, NoRegister, NoLaunch, RemoveData, FromTemp;
        public string Dir, Log, BrowserDir;
        public int Parent;

        public static Options Parse(string[] args)
        {
            Options o = new Options();
            foreach (string raw in args)
            {
                string arg = raw.Trim();
                string lower = arg.ToLowerInvariant();
                if (lower == "/quiet" || lower == "/s" || lower == "/silent") o.Quiet = true;
                else if (lower == "/uninstall") o.Uninstall = true;
                else if (lower == "/nodesktop") o.NoDesktop = true;
                else if (lower == "/noshortcuts") o.NoShortcuts = true;
                else if (lower == "/noregister") o.NoRegister = true;
                else if (lower == "/nolaunch") o.NoLaunch = true;
                else if (lower == "/removedata") o.RemoveData = true;
                else if (lower == "/fromtemp") o.FromTemp = true;
                else if (lower.StartsWith("/dir=")) o.Dir = arg.Substring(5).Trim('"');
                else if (lower.StartsWith("/browserdir=")) o.BrowserDir = arg.Substring(12).Trim('"');
                else if (lower.StartsWith("/log=")) o.Log = arg.Substring(5).Trim('"');
                else if (lower.StartsWith("/parent=")) int.TryParse(arg.Substring(8), out o.Parent);
            }
            return o;
        }
    }

    static class Setup
    {
        public static readonly StringBuilder Journal = new StringBuilder();
        public static readonly List<string> Warnings = new List<string>();  // shown when the install finishes

        public static void Log(string message)
        {
            lock (Journal) Journal.AppendLine(DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " " + message);
        }

        public static string DefaultRoot()
        {
            // Not AppData: apps packaged as MSIX (e.g. the Claude desktop app) redirect AppData writes of the
            // programs they start into their private folder, which would split the data in two.
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), Product.FolderName);
        }

        public static string RegisteredRoot()
        {
            using (RegistryKey key = Registry.CurrentUser.OpenSubKey(Product.UninstallKey))
            {
                string value = key == null ? null : key.GetValue("InstallLocation") as string;
                return string.IsNullOrEmpty(value) ? null : value;
            }
        }

        public static string HomePointer()
        {
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), Product.FolderName, "home.txt");
        }

        public static bool HasPayload()
        {
            return Assembly.GetExecutingAssembly().GetManifestResourceInfo("payload.zip") != null;
        }

        public static string AppDir(string root) { return Path.Combine(root, "app"); }
        public static string DefaultBrowserDir(string root) { return Path.Combine(root, "data", "browser"); }

        // The browser folder chosen in the program's settings ("browser_dir" in settings.json), or null.
        public static string ConfiguredBrowserDir(string root)
        {
            try
            {
                string settings = Path.Combine(root, "settings.json");
                if (!File.Exists(settings)) return null;
                System.Text.RegularExpressions.Match match = System.Text.RegularExpressions.Regex.Match(
                    File.ReadAllText(settings, Encoding.UTF8), "\"browser_dir\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"");
                if (!match.Success) return null;
                string value = System.Text.RegularExpressions.Regex.Unescape(match.Groups[1].Value);
                return string.IsNullOrEmpty(value) ? null : Normalize(value);
            }
            catch (Exception ex) { Log("browser_dir: " + ex.Message); return null; }
        }

        public static string CheckBrowserDir(string root, string folder)
        {
            if (string.IsNullOrEmpty(folder)) return null;
            string full = Normalize(folder);
            if (Path.GetPathRoot(full).TrimEnd('\\') == full) return "请选择一个文件夹（不能是整个磁盘）。";
            if (full.Length > 120) return "路径太长，请选短一些的文件夹（浏览器组件里的文件路径很深）。";
            string app = AppDir(root);
            if (full.Equals(app, StringComparison.OrdinalIgnoreCase) || full.StartsWith(app + "\\", StringComparison.OrdinalIgnoreCase))
                return "不能放在程序文件夹 app 里（升级时会被替换）。";
            if (full.IndexOf("\\AppData\\", StringComparison.OrdinalIgnoreCase) >= 0)
                return "请不要放在 AppData 下。";
            return null;
        }
        public static string Python(string root, bool windowed)
        {
            return Path.Combine(AppDir(root), "python", windowed ? "pythonw.exe" : "python.exe");
        }

        public static string Normalize(string path)
        {
            return Path.GetFullPath(path.Trim().Trim('"')).TrimEnd('\\');
        }

        // Windows' classic 260-character path limit: the deepest program file is LongestPath characters below
        // <root>\app.new\, and the browser profile under data\ goes deep too, so keep the root short.
        public static void CheckRoot(string root)
        {
            int max = Math.Min(100, 250 - "\\app.new\\".Length - BuildInfo.LongestPath);
            if (root.Length > max)
                throw new ArgumentException("路径太长（" + root.Length + " 个字符，最多 " + max
                                            + " 个）。请换一个短一些的文件夹，例如 C:\\LitDownloader。");
        }

        public static bool IsUnder(string path, string folder)
        {
            try
            {
                string a = Path.GetFullPath(path).TrimEnd('\\') + "\\";
                string b = Path.GetFullPath(folder).TrimEnd('\\') + "\\";
                return a.StartsWith(b, StringComparison.OrdinalIgnoreCase);
            }
            catch (Exception) { return false; }  // some processes report paths .NET calls illegal
        }

        public static long FolderBytes(string folder)
        {
            long total = 0;
            if (!Directory.Exists(folder)) return 0;
            try
            {
                foreach (string file in Directory.EnumerateFiles(folder, "*", SearchOption.AllDirectories))
                {
                    try { total += new FileInfo(file).Length; } catch (IOException) { }
                }
            }
            catch (Exception) { }
            return total;
        }

        // ------------------------------------------------------------------ processes
        public static int RunHidden(string exe, string arguments, int timeoutMs, out string output)
        {
            ProcessStartInfo info = new ProcessStartInfo(exe, arguments);
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardOutput = true;
            info.RedirectStandardError = true;
            info.StandardOutputEncoding = Encoding.UTF8;
            info.StandardErrorEncoding = Encoding.UTF8;
            info.WorkingDirectory = Path.GetDirectoryName(exe);
            info.EnvironmentVariables["LITDL_OUTPUT_ENCODING"] = "utf-8";
            StringBuilder buffer = new StringBuilder();
            using (Process process = Process.Start(info))
            {
                DataReceivedEventHandler collect = delegate(object sender, DataReceivedEventArgs e)
                {
                    if (e.Data != null) lock (buffer) buffer.AppendLine(e.Data);
                };
                process.OutputDataReceived += collect;
                process.ErrorDataReceived += collect;
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                if (!process.WaitForExit(timeoutMs))
                {
                    try { process.Kill(); } catch (Exception) { }
                    lock (buffer) output = buffer.ToString();
                    return -1;
                }
                process.WaitForExit();
                lock (buffer) output = buffer.ToString();
                return process.ExitCode;
            }
        }

        static List<KeyValuePair<int, string>> OurProcesses(string root)
        {
            List<KeyValuePair<int, string>> found = new List<KeyValuePair<int, string>>();
            List<string> prefixes = new List<string> { AppDir(root) + "\\", AppDir(root) + ".new\\", DefaultBrowserDir(root) + "\\" };
            string browser = ConfiguredBrowserDir(root);
            if (browser != null) prefixes.Add(browser + "\\");
            try
            {
                using (ManagementObjectSearcher searcher = new ManagementObjectSearcher(
                    "SELECT ProcessId, ExecutablePath FROM Win32_Process"))
                {
                    foreach (ManagementObject item in searcher.Get())
                    {
                        try
                        {
                            string path = item["ExecutablePath"] as string;
                            if (string.IsNullOrEmpty(path)) continue;
                            foreach (string prefix in prefixes)
                            {
                                if (path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                                {
                                    found.Add(new KeyValuePair<int, string>(Convert.ToInt32(item["ProcessId"]), path));
                                    break;
                                }
                            }
                        }
                        catch (Exception) { }  // one unreadable process must not hide the others
                    }
                }
            }
            catch (Exception ex) { Log("process list failed: " + ex.Message); }
            int self = Process.GetCurrentProcess().Id;
            found.RemoveAll(delegate(KeyValuePair<int, string> p) { return p.Key == self; });
            return found;
        }

        // Close the browser politely, then end whatever still runs from this installation.
        public static void StopRunning(string root, Func<string, bool> confirm)
        {
            string python = Python(root, false);
            if (File.Exists(python) && OurProcesses(root).Count > 0)
            {
                string output;
                int code = RunHidden(python, "-X utf8 -m " + Product.Module + " stop-browser --home \"" + root + "\"", 60000, out output);
                Log("stop-browser exit " + code + ": " + output.Trim());
            }
            List<KeyValuePair<int, string>> left = OurProcesses(root);
            if (left.Count == 0) return;
            if (!confirm(Product.Name + " 正在运行（" + left.Count + " 个进程），需要先关闭它。\n\n"
                         + "点“确定”关闭后继续；正在进行的下载会中断，重新运行即可续接。"))
                throw new OperationCanceledException("用户取消");
            foreach (KeyValuePair<int, string> item in left)
            {
                try { Process.GetProcessById(item.Key).Kill(); Log("ended " + item.Key + " " + item.Value); }
                catch (Exception ex) { Log("could not end " + item.Key + ": " + ex.Message); }
            }
            for (int i = 0; i < 20 && OurProcesses(root).Count > 0; i++) Thread.Sleep(500);
        }

        public static void DeleteDir(string folder)
        {
            if (!Directory.Exists(folder)) return;
            Exception last = null;
            for (int attempt = 0; attempt < 10; attempt++)
            {
                try
                {
                    foreach (string file in Directory.EnumerateFiles(folder, "*", SearchOption.AllDirectories))
                    {
                        FileAttributes attributes = File.GetAttributes(file);
                        if ((attributes & FileAttributes.ReadOnly) != 0) File.SetAttributes(file, attributes & ~FileAttributes.ReadOnly);
                    }
                    Directory.Delete(folder, true);
                    return;
                }
                catch (Exception ex) { last = ex; Thread.Sleep(700); }
            }
            throw new IOException("无法删除 " + folder + "（文件被占用？）：" + (last == null ? "" : last.Message));
        }

        // Rename first: Windows refuses to rename a folder while a file inside is in use, so nothing has
        // been deleted when the program is still running. The renamed folder is deleted afterwards.
        public static void RemoveProgramFolder(string folder)
        {
            if (!Directory.Exists(folder)) return;
            string retired = folder + ".old-" + Guid.NewGuid().ToString("N").Substring(0, 6);
            Exception last = null;
            for (int attempt = 0; attempt < 8; attempt++)
            {
                try { Directory.Move(folder, retired); last = null; break; }
                catch (Exception ex) { last = ex; Thread.Sleep(750); }
            }
            if (last != null)
                throw new IOException(Product.Name + "的程序文件仍在使用中，请关闭“" + Product.Name + "”窗口和下载浏览器后再试。（" + last.Message + "）");
            try { DeleteDir(retired); }
            catch (Exception ex) { Log("leftover " + retired + ": " + ex.Message); }
        }

        public static void CleanLeftovers(string root)
        {
            try
            {
                foreach (string old in Directory.GetDirectories(root, "app.old-*"))
                {
                    try { DeleteDir(old); } catch (Exception) { }
                }
            }
            catch (Exception) { }
        }

        static void DeleteIfEmpty(string folder)
        {
            try
            {
                if (Directory.Exists(folder) && !Directory.EnumerateFileSystemEntries(folder).GetEnumerator().MoveNext())
                    Directory.Delete(folder);
            }
            catch (Exception) { }
        }

        // ------------------------------------------------------------------ install
        public static void Install(string root, Options options, Action<int, string> progress, Func<string, bool> confirm)
        {
            root = Normalize(root);
            CheckRoot(root);
            string app = AppDir(root);
            string staging = app + ".new";
            Log("install " + BuildInfo.Version + " to " + root);
            progress(0, "准备安装…");
            Directory.CreateDirectory(root);
            string probe = Path.Combine(root, ".write-test");
            File.WriteAllText(probe, "ok");
            File.Delete(probe);

            CleanLeftovers(root);
            if (Directory.Exists(app))
            {
                progress(1, "正在关闭正在运行的旧版本…");
                StopRunning(root, confirm);
            }
            if (Directory.Exists(staging)) DeleteDir(staging);
            Extract(staging, progress);
            if (Directory.Exists(app))
            {
                progress(91, "正在替换旧版本…");
                RemoveProgramFolder(app);
            }
            Directory.Move(staging, app);

            progress(93, "正在检查程序…");
            Directory.CreateDirectory(Path.GetDirectoryName(HomePointer()));
            File.WriteAllText(HomePointer(), root, new UTF8Encoding(false));
            string output;
            int code = RunHidden(Python(root, false), "-X utf8 -m " + Product.Module + " --version", 120000, out output);
            Log("version check exit " + code + ": " + output.Trim());
            if (code != 0 || output.IndexOf(BuildInfo.Version, StringComparison.Ordinal) < 0)
                throw new InvalidOperationException("程序检查失败：" + output.Trim());

            string browserProblem = CheckBrowserDir(root, options.BrowserDir);
            if (browserProblem != null)
            {
                Warnings.Add("浏览器组件仍放在默认位置：" + browserProblem);
                options.BrowserDir = null;
            }
            if (!string.IsNullOrEmpty(options.BrowserDir)
                && !Normalize(options.BrowserDir).Equals(DefaultBrowserDir(root), StringComparison.OrdinalIgnoreCase))
            {
                progress(95, "正在设置浏览器组件的位置…");
                code = RunHidden(Python(root, false), "-X utf8 -m " + Product.Module + " setup --browser-dir \""
                                 + Normalize(options.BrowserDir) + "\" --home \"" + root + "\"", 600000, out output);
                Log("browser dir exit " + code + ": " + output.Trim());
                if (code != 0 && code != 8)  // 8: the first-run choices are still to be made in the window
                    Warnings.Add("浏览器组件的位置没有设置成功，仍使用默认位置（可以在程序的“设置 → 文件位置”里再改）：" + output.Trim());
            }

            if (!options.NoShortcuts)
            {
                progress(96, "正在创建快捷方式…");
                code = RunHidden(Python(root, false), "-X utf8 -m " + Product.Module + " shortcuts"
                                 + (options.NoDesktop ? " --no-desktop" : ""), 120000, out output);
                Log("shortcuts exit " + code + ": " + output.Trim());
                if (code != 0) Log("shortcuts failed (install continues)");
            }
            if (!options.NoRegister)
            {
                progress(98, "正在登记到“已安装的应用”…");
                Register(root);
            }
            progress(100, "安装完成。");
            Log("install finished");
        }

        static void Extract(string target, Action<int, string> progress)
        {
            Directory.CreateDirectory(target);
            string full = Path.GetFullPath(target).TrimEnd('\\') + "\\";
            using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip"))
            using (ZipArchive zip = new ZipArchive(stream, ZipArchiveMode.Read))
            {
                int total = zip.Entries.Count, done = 0;
                foreach (ZipArchiveEntry entry in zip.Entries)
                {
                    string path = Path.GetFullPath(Path.Combine(target, entry.FullName.Replace('/', '\\')));
                    if (!path.StartsWith(full, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("安装包内容异常：" + entry.FullName);
                    if (entry.FullName.EndsWith("/"))
                        Directory.CreateDirectory(path);
                    else
                    {
                        Directory.CreateDirectory(Path.GetDirectoryName(path));
                        entry.ExtractToFile(path, true);
                    }
                    done++;
                    if (done % 40 == 0 || done == total)
                        progress(3 + (int)(87L * done / Math.Max(1, total)), "正在复制文件… " + done + " / " + total);
                }
                Log("extracted " + total + " entries");
            }
        }

        static void Register(string root)
        {
            string app = AppDir(root);
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(Product.UninstallKey))
            {
                key.SetValue("DisplayName", Product.Name);
                key.SetValue("DisplayVersion", BuildInfo.Version);
                key.SetValue("Publisher", "LitDownloader");
                key.SetValue("DisplayIcon", Path.Combine(app, "python", "Lib", "site-packages", Product.Module, "assets", "app.ico"));
                key.SetValue("InstallLocation", root);
                key.SetValue("UninstallString", "\"" + Path.Combine(app, "uninstall.exe") + "\"");
                key.SetValue("QuietUninstallString", "\"" + Path.Combine(app, "uninstall.exe") + "\" /quiet");
                key.SetValue("InstallDate", DateTime.Now.ToString("yyyyMMdd"));
                key.SetValue("EstimatedSize", (int)(BuildInfo.InstalledBytes / 1024), RegistryValueKind.DWord);
                key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
            }
        }

        public static void Launch(string root)
        {
            ProcessStartInfo info = new ProcessStartInfo(Python(root, true), "-X utf8 -m " + Product.Module + ".gui");
            info.UseShellExecute = false;
            info.WorkingDirectory = Path.GetDirectoryName(Python(root, true));
            Process.Start(info);
        }

        // ------------------------------------------------------------------ uninstall
        public static void Uninstall(string root, Options options, Func<string, bool> confirm)
        {
            Log("uninstall from " + root + (options.RemoveData ? " (remove data)" : " (keep data)"));
            StopRunning(root, confirm);
            RemoveProgramFolder(AppDir(root));  // first: if the program is still in use, nothing else is touched
            DeleteDir(AppDir(root) + ".new");
            CleanLeftovers(root);
            foreach (Environment.SpecialFolder place in new Environment.SpecialFolder[] {
                         Environment.SpecialFolder.Programs, Environment.SpecialFolder.DesktopDirectory })
            {
                string link = Path.Combine(Environment.GetFolderPath(place), Product.Shortcut);
                try { if (File.Exists(link)) { File.Delete(link); Log("removed " + link); } }
                catch (Exception ex) { Log("could not remove " + link + ": " + ex.Message); }
            }
            if (options.RemoveData)
            {
                string browser = ConfiguredBrowserDir(root);  // a browser folder outside the data folder
                if (browser != null && Directory.Exists(browser))
                {
                    foreach (string part in Directory.GetDirectories(browser, "chromium-*")) DeleteDir(part);
                    try { File.Delete(Path.Combine(browser, ".welcome_shown")); } catch (Exception) { }
                    DeleteIfEmpty(browser);
                    Log("removed browser component in " + browser);
                }
                DeleteDir(Path.Combine(root, "data"));
                DeleteDir(Path.Combine(root, "runs"));
                try { File.Delete(Path.Combine(root, "settings.json")); } catch (Exception) { }
            }
            try
            {
                string pointer = HomePointer();
                if (File.Exists(pointer) && string.Equals(Normalize(File.ReadAllText(pointer, Encoding.UTF8)), root,
                                                          StringComparison.OrdinalIgnoreCase))
                    File.Delete(pointer);
                DeleteIfEmpty(Path.GetDirectoryName(pointer));
            }
            catch (Exception ex) { Log("home pointer: " + ex.Message); }
            string registered = RegisteredRoot();
            if (registered != null && string.Equals(Normalize(registered), root, StringComparison.OrdinalIgnoreCase))
                Registry.CurrentUser.DeleteSubKeyTree(Product.UninstallKey, false);
            DeleteIfEmpty(root);
            Log("uninstall finished");
        }

        public static void WriteJournal(string root, Options options)
        {
            string text;
            lock (Journal) text = Journal.ToString();
            try
            {
                if (root != null && Directory.Exists(AppDir(root)))
                    File.WriteAllText(Path.Combine(AppDir(root), "install.log"), text, new UTF8Encoding(false));
            }
            catch (Exception) { }
            try { if (!string.IsNullOrEmpty(options.Log)) File.AppendAllText(options.Log, text, new UTF8Encoding(false)); }
            catch (Exception) { }
        }
    }

    // ====================================================================== window
    class InstallForm : Form
    {
        readonly Options options;
        readonly float scale;
        readonly TextBox pathBox = new TextBox();
        readonly Button browse = new Button();
        readonly CheckBox desktop = new CheckBox();
        readonly CheckBox launch = new CheckBox();
        readonly CheckBox browserCustom = new CheckBox();
        readonly TextBox browserBox = new TextBox();
        readonly Button browserBrowse = new Button();
        readonly bool upgrading;
        bool browserEdited;
        readonly ProgressBar bar = new ProgressBar();
        readonly Label status = new Label();
        readonly Button go = new Button();
        readonly Button cancel = new Button();
        bool running, finished;
        public int ExitCode = 1;

        int Px(float value) { return (int)Math.Round(value * scale); }

        Label Text1(string text, Font font, Color color, int width)
        {
            Label label = new Label();
            label.Text = text;
            label.AutoSize = true;
            label.MaximumSize = new Size(Px(width), 0);
            if (font != null) label.Font = font;
            if (color != Color.Empty) label.ForeColor = color;
            label.Margin = new Padding(0, 0, 0, Px(8));
            return label;
        }

        public InstallForm(Options options, string root)
        {
            this.options = options;
            using (Graphics g = CreateGraphics()) scale = g.DpiX / 96f;
            Text = Product.Name + " " + BuildInfo.Version + " 安装";
            Font = new Font("Microsoft YaHei UI", 9f);
            AutoScaleMode = AutoScaleMode.None;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            AutoSize = true;
            AutoSizeMode = AutoSizeMode.GrowAndShrink;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch (Exception) { }

            TableLayoutPanel table = new TableLayoutPanel();
            table.ColumnCount = 1;
            table.AutoSize = true;
            table.AutoSizeMode = AutoSizeMode.GrowAndShrink;
            table.Padding = new Padding(Px(20), Px(16), Px(20), Px(14));
            int width = 470;

            table.Controls.Add(Text1(Product.Name + "  " + BuildInfo.Version, new Font("Microsoft YaHei UI", 13f, FontStyle.Bold), Color.Empty, width));
            table.Controls.Add(Text1("输入 DOI 或文献题目，用你所在机构的订阅权限下载文献，保存到文件夹或 Zotero。",
                                     null, Color.Empty, width));
            table.Controls.Add(Text1("安装位置（程序、设置和下载的文献默认都放在这里）：", null, Color.Empty, width));

            TableLayoutPanel pathRow = new TableLayoutPanel();
            pathRow.ColumnCount = 2;
            pathRow.AutoSize = true;
            pathRow.Margin = new Padding(0, 0, 0, Px(4));
            pathBox.Text = root;
            pathBox.Width = Px(width - 90);
            pathBox.Margin = new Padding(0, Px(2), Px(6), 0);
            browse.Text = "浏览…";
            browse.AutoSize = true;
            browse.Margin = new Padding(0);
            browse.Click += delegate { ChooseFolder(); };
            pathRow.Controls.Add(pathBox, 0, 0);
            pathRow.Controls.Add(browse, 1, 0);
            table.Controls.Add(pathRow);

            table.Controls.Add(Text1("需要约 " + (BuildInfo.InstalledBytes / 1048576) + " MB；另外还要下载约 540 MB 的浏览器组件（只下载一次，完成首次设置后在后台进行）。"
                                     + "不需要管理员权限。", null, Color.DimGray, width));

            upgrading = Setup.RegisteredRoot() != null;
            if (!upgrading)  // on an upgrade the place stays as it is (the program's settings can change it)
            {
                browserCustom.Text = "把浏览器组件（约 540 MB）放到别的位置，例如空间更大的磁盘：";
                browserCustom.AutoSize = true;
                browserCustom.Margin = new Padding(Px(3), 0, 0, Px(2));
                browserCustom.Checked = !string.IsNullOrEmpty(options.BrowserDir);
                browserCustom.CheckedChanged += delegate { browserBox.Enabled = browserBrowse.Enabled = browserCustom.Checked; };
                table.Controls.Add(browserCustom);
                TableLayoutPanel browserRow = new TableLayoutPanel();
                browserRow.ColumnCount = 2;
                browserRow.AutoSize = true;
                browserRow.Margin = new Padding(Px(20), 0, 0, Px(10));
                browserBox.Text = options.BrowserDir ?? Setup.DefaultBrowserDir(root);
                browserBox.Width = Px(width - 110);
                browserBox.Margin = new Padding(0, Px(2), Px(6), 0);
                browserBox.Enabled = browserCustom.Checked;
                browserBox.KeyPress += delegate { browserEdited = true; };
                browserBrowse.Text = "浏览…";
                browserBrowse.AutoSize = true;
                browserBrowse.Margin = new Padding(0);
                browserBrowse.Enabled = browserCustom.Checked;
                browserBrowse.Click += delegate { ChooseBrowserFolder(); };
                browserRow.Controls.Add(browserBox, 0, 0);
                browserRow.Controls.Add(browserBrowse, 1, 0);
                table.Controls.Add(browserRow);
                pathBox.TextChanged += delegate
                {
                    if (browserEdited) return;
                    try { browserBox.Text = Setup.DefaultBrowserDir(pathBox.Text.Trim().Trim('"')); }
                    catch (Exception) { }
                };
            }
            desktop.Text = "创建桌面快捷方式";
            desktop.Checked = !options.NoDesktop;
            desktop.AutoSize = true;
            launch.Text = "安装完成后打开";
            launch.Checked = !options.NoLaunch;
            launch.AutoSize = true;
            launch.Margin = new Padding(Px(3), 0, 0, Px(10));
            table.Controls.Add(desktop);
            table.Controls.Add(launch);

            bar.Width = Px(width);
            bar.Height = Px(16);
            bar.Visible = false;
            table.Controls.Add(bar);
            status.AutoSize = true;
            status.MaximumSize = new Size(Px(width), 0);
            status.ForeColor = Color.DimGray;
            status.Margin = new Padding(0, Px(4), 0, Px(8));
            table.Controls.Add(status);

            FlowLayoutPanel buttons = new FlowLayoutPanel();
            buttons.FlowDirection = FlowDirection.RightToLeft;
            buttons.AutoSize = true;
            buttons.Dock = DockStyle.Fill;
            buttons.Margin = new Padding(0);
            cancel.Text = "取消";
            cancel.Size = new Size(Px(90), Px(30));
            cancel.Click += delegate { Close(); };
            go.Text = "安装";
            go.Size = new Size(Px(90), Px(30));
            go.Margin = new Padding(0, 3, Px(8), 3);
            go.Click += delegate { OnGo(); };
            buttons.Controls.Add(cancel);
            buttons.Controls.Add(go);
            table.Controls.Add(buttons);

            Controls.Add(table);
            AcceptButton = go;
            CancelButton = cancel;
            if (Setup.RegisteredRoot() != null)
                status.Text = "已安装过" + Product.Name + "，将升级到 " + BuildInfo.Version + "。你的设置、登录状态和下载的文献会保留。";
            FormClosing += delegate(object sender, FormClosingEventArgs e) { if (running) e.Cancel = true; };
        }

        void ChooseFolder()
        {
            using (FolderBrowserDialog dialog = new FolderBrowserDialog())
            {
                dialog.Description = "选择安装位置";
                dialog.ShowNewFolderButton = true;
                if (dialog.ShowDialog(this) != DialogResult.OK) return;
                string chosen = dialog.SelectedPath;
                bool ours = File.Exists(Path.Combine(chosen, "app", "uninstall.exe"));
                bool empty = !Directory.EnumerateFileSystemEntries(chosen).GetEnumerator().MoveNext();
                if (!ours && !empty && !chosen.TrimEnd('\\').EndsWith(Product.FolderName, StringComparison.OrdinalIgnoreCase))
                    chosen = Path.Combine(chosen, Product.FolderName);
                pathBox.Text = chosen;
            }
        }

        void ChooseBrowserFolder()
        {
            using (FolderBrowserDialog dialog = new FolderBrowserDialog())
            {
                dialog.Description = "选择存放浏览器组件的文件夹（约 540 MB）";
                dialog.ShowNewFolderButton = true;
                if (dialog.ShowDialog(this) != DialogResult.OK) return;
                string chosen = dialog.SelectedPath;
                bool empty = !Directory.EnumerateFileSystemEntries(chosen).GetEnumerator().MoveNext();
                if (!empty && !Path.GetFileName(chosen.TrimEnd('\\')).StartsWith(Product.FolderName, StringComparison.OrdinalIgnoreCase))
                    chosen = Path.Combine(chosen, Product.FolderName + "-browser");  // never mix it into other files
                browserBox.Text = chosen;
                browserEdited = true;
            }
        }

        bool Ask(string message)
        {
            return (bool)Invoke((Func<bool>)delegate
            {
                return MessageBox.Show(this, message, Text, MessageBoxButtons.OKCancel, MessageBoxIcon.Warning) == DialogResult.OK;
            });
        }

        void OnGo()
        {
            string root = pathBox.Text.Trim().Trim('"');
            if (finished)
            {
                if (launch.Checked)
                {
                    try { Setup.Launch(Setup.Normalize(root)); }
                    catch (Exception ex) { MessageBox.Show(this, "打开失败：" + ex.Message, Text); }
                }
                Close();
                return;
            }
            try
            {
                if (!Path.IsPathRooted(root) || Path.GetPathRoot(Path.GetFullPath(root)).TrimEnd('\\') == Path.GetFullPath(root).TrimEnd('\\'))
                    throw new ArgumentException("请选择一个文件夹（不能是整个磁盘）。");
                root = Setup.Normalize(root);
                Setup.CheckRoot(root);
                string browserDir = null;
                if (!upgrading && browserCustom.Checked)
                {
                    string problem = Setup.CheckBrowserDir(root, browserBox.Text.Trim().Trim('"'));
                    if (problem != null) throw new ArgumentException("浏览器组件的位置：" + problem);
                    browserDir = Setup.Normalize(browserBox.Text);
                }
                string browserRoot = Path.GetPathRoot(browserDir ?? root);
                foreach (string place in new string[] { Path.GetPathRoot(root), browserRoot })
                {
                    long needed = (place == Path.GetPathRoot(root) ? BuildInfo.InstalledBytes : 0)
                                  + (place == browserRoot ? Product.BrowserBytes : 0);
                    DriveInfo drive = new DriveInfo(place);
                    if (drive.IsReady && drive.AvailableFreeSpace < needed
                        && MessageBox.Show(this, place + " 盘的剩余空间不足 " + (needed / 1048576) + " MB，可能装不下。仍要继续吗？",
                                           Text, MessageBoxButtons.YesNo, MessageBoxIcon.Warning) != DialogResult.Yes)
                        return;
                    if (browserRoot == Path.GetPathRoot(root)) break;
                }
                options.BrowserDir = browserDir;
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "安装位置无效：" + ex.Message, Text, MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            running = true;
            options.NoDesktop = !desktop.Checked;
            pathBox.Enabled = browse.Enabled = desktop.Enabled = go.Enabled = cancel.Enabled = false;
            browserCustom.Enabled = browserBox.Enabled = browserBrowse.Enabled = false;
            bar.Visible = true;
            Thread worker = new Thread(delegate()
            {
                try
                {
                    Setup.Install(root, options, Report, Ask);
                    Setup.WriteJournal(root, options);
                    BeginInvoke((Action)delegate { Done(); });
                }
                catch (Exception ex)
                {
                    Setup.Log("failed: " + ex);
                    Setup.WriteJournal(root, options);
                    BeginInvoke((Action)delegate { Failed(ex); });
                }
            });
            worker.IsBackground = true;
            worker.Start();
        }

        void Report(int percent, string message)
        {
            BeginInvoke((Action)delegate
            {
                bar.Value = Math.Max(0, Math.Min(100, percent));
                status.Text = message;
            });
        }

        void Done()
        {
            running = false;
            finished = true;
            ExitCode = 0;
            status.ForeColor = Color.DarkGreen;
            status.Text = "安装完成。可以从开始菜单" + (desktop.Checked ? "或桌面" : "") + "打开“" + Product.Name
                          + "”；第一次打开会有设置向导。";
            go.Text = "完成";
            go.Enabled = true;
            launch.Enabled = true;
            cancel.Visible = false;
            go.Focus();
            if (Setup.Warnings.Count > 0)
                MessageBox.Show(this, string.Join("\n\n", Setup.Warnings.ToArray()), Text, MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }

        void Failed(Exception ex)
        {
            running = false;
            status.ForeColor = Color.Firebrick;
            bool cancelled = ex is OperationCanceledException;
            status.Text = cancelled ? "已取消。" : "安装没有完成：" + ex.Message;
            pathBox.Enabled = browse.Enabled = desktop.Enabled = go.Enabled = cancel.Enabled = true;
            browserCustom.Enabled = true;
            browserBox.Enabled = browserBrowse.Enabled = browserCustom.Checked;
            bar.Visible = false;
            if (!cancelled)
                MessageBox.Show(this, "安装没有完成：\n\n" + ex.Message, Text, MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    // ====================================================================== entry
    static class Program
    {
        [STAThread]
        static int Main(string[] args)
        {
            Options options = Options.Parse(args);
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            if (options.Uninstall || !Setup.HasPayload()) return RunUninstall(options);
            string root = options.Dir ?? Setup.RegisteredRoot() ?? Setup.DefaultRoot();
            if (options.Quiet)
            {
                try
                {
                    Setup.Install(root, options, delegate(int p, string m) { }, delegate(string m) { return true; });
                    Setup.WriteJournal(Setup.Normalize(root), options);
                    if (!options.NoLaunch) Setup.Launch(Setup.Normalize(root));
                    return 0;
                }
                catch (Exception ex)
                {
                    Setup.Log("failed: " + ex);
                    Setup.WriteJournal(Setup.Normalize(root), options);
                    return 1;
                }
            }
            InstallForm form = new InstallForm(options, root);
            Application.Run(form);
            return form.ExitCode;
        }

        static int RunUninstall(Options options)
        {
            string self = Application.ExecutablePath;
            string root = options.Dir;
            if (root == null && Path.GetFileName(Path.GetDirectoryName(self)).Equals("app", StringComparison.OrdinalIgnoreCase))
                root = Path.GetDirectoryName(Path.GetDirectoryName(self));
            if (root == null) root = Setup.RegisteredRoot();
            if (root == null || !Directory.Exists(root))
            {
                if (!options.Quiet) MessageBox.Show("找不到" + Product.Name + "的安装位置。", Product.Name);
                return 1;
            }
            root = Setup.Normalize(root);

            // A running program cannot delete itself: continue from a copy in the temp folder.
            if (!options.FromTemp && Setup.IsUnder(self, Setup.AppDir(root)))
            {
                string copy = Path.Combine(Path.GetTempPath(), "LitDownloader-uninstall-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".exe");
                File.Copy(self, copy);
                string arguments = "/uninstall /fromtemp /parent=" + Process.GetCurrentProcess().Id + " /dir=\"" + root + "\""
                                   + (options.Quiet ? " /quiet" : "") + (options.RemoveData ? " /removedata" : "")
                                   + (string.IsNullOrEmpty(options.Log) ? "" : " /log=\"" + options.Log + "\"");
                Process.Start(copy, arguments);
                return 0;  // exit at once: this exe lives in the folder that is about to be deleted
            }
            if (options.Parent > 0)
            {
                try { Process.GetProcessById(options.Parent).WaitForExit(15000); }
                catch (Exception) { }  // already gone
            }

            int code = 0;
            try
            {
                if (!options.Quiet)
                {
                    if (MessageBox.Show("确定要卸载" + Product.Name + "吗？", Product.Name, MessageBoxButtons.YesNo,
                                        MessageBoxIcon.Question) != DialogResult.Yes)
                        return 1;
                    long bytes = Setup.FolderBytes(Path.Combine(root, "data")) + Setup.FolderBytes(Path.Combine(root, "runs"));
                    options.RemoveData = MessageBox.Show(
                        "是否同时删除浏览器组件、学校登录状态、任务记录和设置（约 " + (bytes / 1048576) + " MB）？\n\n"
                        + "选“否”则保留它们，以后重新安装可以直接接着用。\n下载的文献（library 文件夹）不会被删除。",
                        Product.Name, MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
                }
                Func<string, bool> confirm = options.Quiet ? (Func<string, bool>)delegate(string m) { return true; }
                    : delegate(string m) { return MessageBox.Show(m, Product.Name, MessageBoxButtons.OKCancel, MessageBoxIcon.Warning) == DialogResult.OK; };
                Setup.Uninstall(root, options, confirm);
                if (!options.Quiet)
                {
                    string library = Path.Combine(root, "library");
                    MessageBox.Show(Product.Name + "已卸载。" + (Directory.Exists(library) ? "\n\n下载的文献仍保存在：\n" + library : ""),
                                    Product.Name, MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
            }
            catch (Exception ex)
            {
                code = 1;
                Setup.Log("uninstall failed: " + ex);
                if (!options.Quiet && !(ex is OperationCanceledException))
                    MessageBox.Show("卸载没有完成：\n\n" + ex.Message, Product.Name, MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            if (string.IsNullOrEmpty(options.Log))  // the program folder is gone: keep the record in TEMP
                options.Log = Path.Combine(Path.GetTempPath(), "LitDownloader-uninstall.log");
            Setup.WriteJournal(null, options);
            if (options.FromTemp)
            {
                ProcessStartInfo cleanup = new ProcessStartInfo("cmd.exe",
                    "/c ping 127.0.0.1 -n 3 > nul & del /f /q \"" + self + "\"");
                cleanup.CreateNoWindow = true;
                cleanup.UseShellExecute = false;
                try { Process.Start(cleanup); } catch (Exception) { }
            }
            return code;
        }
    }
}
