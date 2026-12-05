using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Windows.Forms;
using Microsoft.Win32;

namespace PrekikoeruUninstall
{
    internal static class Program
    {
        private const string AppName = "prekikoeru";
        private const string ManifestFileName = ".install-manifest.txt";
        private const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\prekikoeru";

        [STAThread]
        private static int Main(string[] args)
        {
            bool quiet = false;
            bool keepData = true;
            string dir = null;
            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (a.Equals("/quiet", StringComparison.OrdinalIgnoreCase) ||
                    a.Equals("/s", StringComparison.OrdinalIgnoreCase))
                    quiet = true;
                else if (a.Equals("/keepdata", StringComparison.OrdinalIgnoreCase))
                    keepData = true;
                else if (a.Equals("/deletedata", StringComparison.OrdinalIgnoreCase))
                    keepData = false;
                else if (a.StartsWith("/dir=", StringComparison.OrdinalIgnoreCase))
                    dir = a.Substring(5).Trim('"');
            }

            if (String.IsNullOrEmpty(dir))
                dir = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
            if (String.IsNullOrEmpty(dir) || !Directory.Exists(dir))
            {
                if (!quiet) MessageBox.Show("找不到安装目录，无法卸载。\n" + dir, AppName,
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 2;
            }

            if (!quiet)
            {
                DialogResult ok = MessageBox.Show(
                    "确定要卸载 " + AppName + " 吗？\n\n安装位置：" + dir,
                    AppName + " 卸载", MessageBoxButtons.YesNo, MessageBoxIcon.Question,
                    MessageBoxDefaultButton.Button2);
                if (ok != DialogResult.Yes) return 0;

                DialogResult data = MessageBox.Show(
                    "是否同时删除数据目录？\n\n" + Path.Combine(dir, "data") +
                    "\n\n里面是配置、密码库、去重记录与日志。\n选「否」= 保留（以后重装可继续用）。",
                    AppName + " 卸载", MessageBoxButtons.YesNoCancel, MessageBoxIcon.Warning,
                    MessageBoxDefaultButton.Button2);
                if (data == DialogResult.Cancel) return 0;
                keepData = data == DialogResult.No;
            }

            string error;
            bool done = Remove(dir, keepData, out error);
            if (!done)
            {
                if (!quiet) MessageBox.Show("卸载未完全成功：" + error, AppName,
                    MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return 1;
            }
            return 0;
        }

        /// <summary>按安装清单删程序文件、快捷方式与注册表；data 目录按 keepData 决定，绝不盲删旁路文件。</summary>
        internal static bool Remove(string dir, bool keepData, out string error)
        {
            error = "";
            try
            {
                string fullDir = Path.GetFullPath(dir).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                if (String.IsNullOrEmpty(Path.GetFileName(fullDir)))
                {
                    error = "拒绝清理磁盘根目录：" + fullDir;
                    return false;
                }

                string self = Assembly.GetExecutingAssembly().Location;
                string dataDir = Path.Combine(fullDir, "data");
                string manifestPath = Path.Combine(fullDir, ManifestFileName);
                bool hasManifest = File.Exists(manifestPath);

                // 无清单时仅在目录名确为 prekikoeru 且含特征程序文件时才允许旧版兼容清理，防止误删用户目录
                if (!hasManifest)
                {
                    bool looksLikeLegacyInstall =
                        String.Equals(Path.GetFileName(fullDir), AppName, StringComparison.OrdinalIgnoreCase) &&
                        File.Exists(Path.Combine(fullDir, "prekikoeru.exe")) &&
                        File.Exists(Path.Combine(fullDir, "base_library.zip"));
                    if (!looksLikeLegacyInstall)
                    {
                        error = "未找到安装清单（" + ManifestFileName + "），为保护同目录其它文件，已中止自动删除：" + fullDir;
                        return false;
                    }
                }

                KillRunning();
                RemoveShortcuts();
                RemoveRegistry();

                if (hasManifest)
                {
                    HashSet<string> candidateDirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                    string[] entries = File.ReadAllLines(manifestPath, Encoding.UTF8);
                    foreach (string raw in entries)
                    {
                        string rel = (raw ?? "").Trim();
                        if (rel.Length == 0) continue;
                        rel = rel.Replace('/', Path.DirectorySeparatorChar);
                        string target;
                        try { target = Path.GetFullPath(Path.Combine(fullDir, rel)); }
                        catch { continue; }
                        if (!IsUnder(target, fullDir)) continue;
                        if (IsSelf(target, self)) continue;
                        if (keepData && IsUnder(target, dataDir)) continue;

                        if (File.Exists(target))
                        {
                            try { File.SetAttributes(target, FileAttributes.Normal); File.Delete(target); }
                            catch (Exception ex) { error += ex.Message + "; "; }
                        }

                        string parent = Path.GetDirectoryName(target);
                        while (!String.IsNullOrEmpty(parent) && IsUnder(parent, fullDir))
                        {
                            candidateDirs.Add(parent);
                            parent = Path.GetDirectoryName(parent);
                        }
                    }

                    try { File.SetAttributes(manifestPath, FileAttributes.Normal); File.Delete(manifestPath); }
                    catch (Exception ex) { error += ex.Message + "; "; }

                    string[] sortedDirs = new string[candidateDirs.Count];
                    candidateDirs.CopyTo(sortedDirs);
                    foreach (string sub in SortDeepestFirst(sortedDirs))
                    {
                        if (keepData && (String.Equals(sub, dataDir, StringComparison.OrdinalIgnoreCase) || IsUnder(sub, dataDir)))
                            continue;
                        try
                        {
                            if (Directory.Exists(sub) && Directory.GetFileSystemEntries(sub).Length == 0)
                                Directory.Delete(sub, false);
                        }
                        catch { }
                    }
                }
                else
                {
                    foreach (string file in Directory.GetFiles(fullDir, "*", SearchOption.AllDirectories))
                    {
                        if (IsSelf(file, self)) continue;
                        if (keepData && IsUnder(file, dataDir)) continue;
                        try { File.SetAttributes(file, FileAttributes.Normal); File.Delete(file); }
                        catch (Exception ex) { error += ex.Message + "; "; }
                    }

                    foreach (string sub in SortDeepestFirst(Directory.GetDirectories(fullDir, "*", SearchOption.AllDirectories)))
                    {
                        if (keepData && (String.Equals(sub, dataDir, StringComparison.OrdinalIgnoreCase) || IsUnder(sub, dataDir)))
                            continue;
                        try
                        {
                            if (Directory.Exists(sub) && Directory.GetFileSystemEntries(sub).Length == 0)
                                Directory.Delete(sub, false);
                        }
                        catch { }
                    }
                }

                if (!keepData && Directory.Exists(dataDir))
                {
                    try { Directory.Delete(dataDir, true); }
                    catch (Exception ex) { error += ex.Message + "; "; }
                }

                ScheduleSelfDelete(fullDir, self);
                return error.Length == 0;
            }
            catch (Exception ex)
            {
                error = ex.Message;
                return false;
            }
        }

        private static string[] SortDeepestFirst(string[] dirs)
        {
            Array.Sort(dirs, delegate(string a, string b) { return b.Length.CompareTo(a.Length); });
            return dirs;
        }

        private static bool IsSelf(string file, string self)
        {
            return String.Equals(Path.GetFullPath(file), Path.GetFullPath(self), StringComparison.OrdinalIgnoreCase);
        }

        private static bool IsUnder(string path, string dir)
        {
            string root = Path.GetFullPath(dir).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
            return Path.GetFullPath(path).StartsWith(root, StringComparison.OrdinalIgnoreCase);
        }

        private static void KillRunning()
        {
            foreach (Process p in Process.GetProcessesByName("prekikoeru"))
            {
                try
                {
                    if (!p.CloseMainWindow()) p.Kill();
                    p.WaitForExit(3000);
                    if (!p.HasExited) p.Kill();
                }
                catch { }
                finally { try { p.Dispose(); } catch { } }
            }
            System.Threading.Thread.Sleep(300);
        }

        private static void RemoveShortcuts()
        {
            try
            {
                string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                if (!String.IsNullOrEmpty(desktop))
                {
                    string lnk = Path.Combine(desktop, "prekikoeru.lnk");
                    if (File.Exists(lnk)) File.Delete(lnk);
                }
                string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
                if (!String.IsNullOrEmpty(programs))
                {
                    string folder = Path.Combine(programs, "prekikoeru");
                    if (Directory.Exists(folder)) Directory.Delete(folder, true);
                }
            }
            catch { }
        }

        private static void RemoveRegistry()
        {
            try { Registry.CurrentUser.DeleteSubKeyTree(UninstallKey, false); }
            catch { }
        }

        /// <summary>卸载器自己删不掉自己，交一个 2 秒后的 cmd 收尾。</summary>
        private static void ScheduleSelfDelete(string dir, string self)
        {
            try
            {
                string cmd = "@echo off\r\n" +
                    "ping -n 3 127.0.0.1 >nul\r\n" +
                    "del /f /q \"" + self + "\" >nul 2>nul\r\n" +
                    "rmdir \"" + dir + "\" >nul 2>nul\r\n" +
                    "del /f /q \"%~f0\" >nul 2>nul\r\n";
                string shim = Path.Combine(Path.GetTempPath(), "pk-uninstall-" + Guid.NewGuid().ToString("N") + ".cmd");
                File.WriteAllText(shim, cmd);
                Process.Start(new ProcessStartInfo("cmd.exe", "/c \"" + shim + "\"")
                {
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    WindowStyle = ProcessWindowStyle.Hidden,
                });
            }
            catch { }
        }
    }
}
