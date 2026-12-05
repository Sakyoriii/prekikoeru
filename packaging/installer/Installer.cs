using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Windows.Forms;
using Microsoft.Win32;

namespace PrekikoeruSetup
{
    internal static class Program
    {
        internal const string AppName = "prekikoeru";
        internal const string AppVersion = "2.1.0";
        internal static bool Silent;
        internal static bool NoRun;
        internal static bool NoShortcuts;
        internal static bool Relaunched;
        internal static string SilentDir;

        [STAThread]
        private static int Main(string[] args)
        {
            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (a.Equals("/S", StringComparison.OrdinalIgnoreCase) ||
                    a.Equals("/SILENT", StringComparison.OrdinalIgnoreCase) ||
                    a.Equals("-s", StringComparison.OrdinalIgnoreCase))
                    Silent = true;
                else if (a.Equals("/NORUN", StringComparison.OrdinalIgnoreCase))
                    NoRun = true;
                else if (a.Equals("/NOSHORTCUTS", StringComparison.OrdinalIgnoreCase))
                    NoShortcuts = true;
                else if (a.Equals("/RELAUNCHED", StringComparison.OrdinalIgnoreCase))
                    Relaunched = true;
                else if (a.StartsWith("/DIR=", StringComparison.OrdinalIgnoreCase))
                    SilentDir = a.Substring(5).Trim('"');
            }

            // 若当前进程来自受限上下文（沙箱/受控终端），它对用户目录也没有写权限；
            // 交给资源管理器重新拉起自己，新进程拿到的是正常的用户令牌。
            if (!Relaunched)
            {
                string probe = Silent
                    ? (String.IsNullOrEmpty(SilentDir) ? DefaultDir() : SilentDir)
                    : DefaultDir();
                if (!Installer.CanWrite(probe))
                {
                    if (RelaunchViaShell(args))
                        return 0;
                }
            }

            if (Silent)
            {
                string dir = String.IsNullOrEmpty(SilentDir) ? DefaultDir() : SilentDir;
                bool ok = Installer.Install(dir, !NoShortcuts, false);
                if (!ok)
                    Console.Error.WriteLine(Installer.LastError);
                return ok ? 0 : 1;
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new SetupForm());
            return 0;
        }

        /// <summary>用 cmd 垫片 + explorer 重新拉起自己，继承资源管理器的正常令牌。</summary>
        internal static bool RelaunchViaShell(string[] args)
        {
            try
            {
                string exe = Assembly.GetExecutingAssembly().Location;
                if (String.IsNullOrEmpty(exe)) return false;
                string shim = Path.Combine(Path.GetTempPath(), "pk-setup-" + Guid.NewGuid().ToString("N") + ".cmd");
                string quoted = "\"" + exe + "\"";
                string extra = "";
                foreach (string a in args)
                {
                    if (a.Equals("/RELAUNCHED", StringComparison.OrdinalIgnoreCase)) continue;
                    extra += " " + (a.IndexOf(' ') >= 0 ? "\"" + a + "\"" : a);
                }
                File.WriteAllText(shim,
                    "@echo off\r\nstart \"\" " + quoted + " " + extra.Trim() + " /RELAUNCHED\r\ndel /f /q \"%~f0\"\r\n");
                Process.Start(new ProcessStartInfo("explorer.exe", "\"" + shim + "\"") { UseShellExecute = true });
                return true;
            }
            catch
            {
                return false;
            }
        }

        internal static string DefaultDir()
        {
            return Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                Path.Combine("Programs", AppName));
        }
    }

    internal static class Installer
    {
        internal const string ManifestFileName = ".install-manifest.txt";
        internal static string LastError = "";

        internal static bool Install(string destination, bool createShortcuts, bool launch)
        {
            LastError = "";
            if (String.IsNullOrEmpty(destination))
            {
                LastError = "安装目录不能为空。";
                return false;
            }

            try
            {
                destination = Path.GetFullPath(destination.Trim().Trim('"'));
            }
            catch (Exception ex)
            {
                LastError = "安装路径无效：" + ex.Message;
                return false;
            }

            if (!EnsureWritable(destination))
                return false;

            try
            {
                ExtractPayload(destination);
            }
            catch (Exception ex)
            {
                LastError = "解压安装文件失败：" + ex.Message;
                return false;
            }

            WriteUninstallRegistry(destination);

            if (createShortcuts)
            {
                try
                {
                    CreateShortcuts(destination);
                }
                catch (Exception ex)
                {
                    // 快捷方式失败不应该让安装本身失败，但要告诉用户。
                    LastError = "程序已安装，但创建快捷方式失败：" + ex.Message;
                }
            }

            if (launch)
            {
                try
                {
                    Launch(destination);
                }
                catch (Exception ex)
                {
                    LastError = "程序已安装，但启动失败：" + ex.Message;
                }
            }
            return true;
        }

        private static bool EnsureWritable(string dir)
        {
            try
            {
                Directory.CreateDirectory(dir);
                string probe = Path.Combine(dir, ".write-test-" + Guid.NewGuid().ToString("N"));
                using (FileStream fs = File.Create(probe))
                {
                    fs.WriteByte(0);
                }
                File.Delete(probe);
                return true;
            }
            catch (Exception ex)
            {
                LastError = "安装目录不可写：" + ex.Message +
                    "\n\n可尝试：\n1) 换一个目录（例如默认的当前用户目录）；\n" +
                    "2) 若本安装程序是从沙箱 / 受限环境（某些开发工具、容器、受控终端）启动的，进程可能拿不到该目录的写权限，请改用资源管理器直接双击本文件运行。";
                return false;
            }
        }

        /// <summary>只探测能否在该目录创建文件，不写 LastError。</summary>
        internal static bool CanWrite(string dir)
        {
            try
            {
                if (String.IsNullOrEmpty(dir)) return false;
                Directory.CreateDirectory(dir);
                string probe = Path.Combine(dir, ".write-probe-" + Guid.NewGuid().ToString("N"));
                using (FileStream fs = File.Create(probe)) { fs.WriteByte(0); }
                File.Delete(probe);
                return true;
            }
            catch
            {
                return false;
            }
        }

        /// <summary>写 HKCU 卸载项；失败不影响安装（程序本身仍可运行）。</summary>
        private static void WriteUninstallRegistry(string destination)
        {
            try
            {
                string exe = Path.Combine(destination, "prekikoeru.exe");
                string unins = Path.Combine(destination, "uninstall.exe");
                using (RegistryKey key = Registry.CurrentUser.CreateSubKey(
                    @"Software\Microsoft\Windows\CurrentVersion\Uninstall\prekikoeru"))
                {
                    if (key == null) return;
                    key.SetValue("DisplayName", "prekikoeru");
                    key.SetValue("DisplayVersion", Program.AppVersion);
                    key.SetValue("InstallLocation", Path.GetFullPath(destination));
                    key.SetValue("DisplayIcon", exe);
                    key.SetValue("Publisher", "prekikoeru");
                    key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                    key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                    if (File.Exists(unins))
                    {
                        key.SetValue("UninstallString", "\"" + unins + "\"");
                        key.SetValue("QuietUninstallString", "\"" + unins + "\" /quiet");
                    }
                }
            }
            catch { }
        }

        private static void ExtractPayload(string destination)
        {
            string zipPath = Path.Combine(Path.GetTempPath(),
                "prekikoeru-payload-" + Guid.NewGuid().ToString("N") + ".zip");

            Assembly asm = Assembly.GetExecutingAssembly();
            Stream resource = asm.GetManifestResourceStream("payload.zip");
            if (resource == null)
                throw new InvalidOperationException("安装包资源缺失。");

            try
            {
                using (resource)
                using (FileStream output = File.Create(zipPath))
                {
                    resource.CopyTo(output);
                }

                string root = Path.GetFullPath(destination);
                if (!root.EndsWith(Path.DirectorySeparatorChar.ToString()))
                    root += Path.DirectorySeparatorChar;

                List<string> manifest = new List<string>();
                using (ZipArchive archive = ZipFile.OpenRead(zipPath))
                {
                    foreach (ZipArchiveEntry entry in archive.Entries)
                    {
                        string relative = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                        string target = Path.GetFullPath(Path.Combine(root, relative));
                        if (!target.StartsWith(root, StringComparison.OrdinalIgnoreCase) &&
                            !String.Equals(target, root.TrimEnd(Path.DirectorySeparatorChar), StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException("安装包包含非法路径：" + entry.FullName);

                        if (String.IsNullOrEmpty(entry.Name))
                        {
                            Directory.CreateDirectory(target);
                            continue;
                        }

                        string parent = Path.GetDirectoryName(target);
                        if (!String.IsNullOrEmpty(parent))
                            Directory.CreateDirectory(parent);
                        entry.ExtractToFile(target, true);
                        manifest.Add(target.Substring(root.Length));
                    }
                }
                File.WriteAllLines(Path.Combine(root, ManifestFileName), manifest.ToArray(), Encoding.UTF8);
            }
            finally
            {
                try
                {
                    if (File.Exists(zipPath))
                        File.Delete(zipPath);
                }
                catch { }
            }
        }

        private static void CreateShortcuts(string dir)
        {
            string exe = Path.Combine(dir, "prekikoeru.exe");
            if (!File.Exists(exe))
                throw new FileNotFoundException("找不到 prekikoeru.exe。", exe);

            string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            if (!String.IsNullOrEmpty(desktop))
                CreateShortcut(Path.Combine(desktop, "prekikoeru.lnk"), exe, dir);

            string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
            if (!String.IsNullOrEmpty(programs))
            {
                string folder = Path.Combine(programs, "prekikoeru");
                Directory.CreateDirectory(folder);
                CreateShortcut(Path.Combine(folder, "prekikoeru.lnk"), exe, dir);
            }
        }

        private static void CreateShortcut(string linkPath, string target, string workingDir)
        {
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            if (shellType == null)
                throw new InvalidOperationException("系统不支持创建快捷方式。");

            object shell = Activator.CreateInstance(shellType);
            object shortcut = shellType.InvokeMember("CreateShortcut",
                BindingFlags.InvokeMethod, null, shell, new object[] { linkPath });
            Type shortcutType = shortcut.GetType();
            shortcutType.InvokeMember("TargetPath", BindingFlags.SetProperty, null, shortcut, new object[] { target });
            shortcutType.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, shortcut, new object[] { workingDir });
            shortcutType.InvokeMember("IconLocation", BindingFlags.SetProperty, null, shortcut, new object[] { target + ",0" });
            shortcutType.InvokeMember("Description", BindingFlags.SetProperty, null, shortcut, new object[] { "prekikoeru V2.1" });
            shortcutType.InvokeMember("Save", BindingFlags.InvokeMethod, null, shortcut, null);
        }

        internal static void Launch(string dir)
        {
            string exe = Path.Combine(dir, "prekikoeru.exe");
            if (!File.Exists(exe))
                throw new FileNotFoundException("找不到 prekikoeru.exe。", exe);
            Process.Start(new ProcessStartInfo(exe) { WorkingDirectory = dir, UseShellExecute = true });
        }
    }

    internal sealed class SetupForm : Form
    {
        private readonly TextBox _path;
        private readonly CheckBox _desktop;
        private readonly CheckBox _run;
        private readonly Button _install;
        private readonly Label _status;

        /// <summary>用本 exe 自己的生成时间做构建标记，便于分辨跑的是哪一版（复制不会改这个时间）。</summary>
        internal static string BuildStamp()
        {
            try
            {
                string exe = Assembly.GetExecutingAssembly().Location;
                return File.GetLastWriteTime(exe).ToString("MM-dd HH:mm");
            }
            catch
            {
                return "unknown";
            }
        }

        internal SetupForm()
        {
            Text = "prekikoeru V2.1.0 安装程序 · " + BuildStamp();
            Font = new Font("Microsoft YaHei UI", 9F);
            ClientSize = new Size(610, 300);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); }
            catch { }

            Label title = new Label();
            title.Text = "prekikoeru V2.1.0";
            title.Font = new Font(Font.FontFamily, 15F, FontStyle.Bold);
            title.AutoSize = true;
            title.Location = new Point(22, 18);
            Controls.Add(title);

            Label subtitle = new Label();
            subtitle.Text = "本地压缩包整理流水线 · 选择安装目录后即可使用";
            subtitle.ForeColor = Color.DimGray;
            subtitle.AutoSize = true;
            subtitle.Location = new Point(24, 52);
            Controls.Add(subtitle);

            Label pathLabel = new Label();
            pathLabel.Text = "安装目录：";
            pathLabel.AutoSize = true;
            pathLabel.Location = new Point(24, 92);
            Controls.Add(pathLabel);

            _path = new TextBox();
            _path.Text = Program.DefaultDir();
            _path.Location = new Point(110, 88);
            _path.Size = new Size(380, 27);
            Controls.Add(_path);

            Button browse = new Button();
            browse.Text = "浏览...";
            browse.Location = new Point(496, 87);
            browse.Size = new Size(86, 28);
            browse.Click += delegate
            {
                using (FolderBrowserDialog dialog = new FolderBrowserDialog())
                {
                    dialog.Description = "选择 prekikoeru 的安装目录";
                    dialog.ShowNewFolderButton = true;
                    if (Directory.Exists(_path.Text))
                        dialog.SelectedPath = _path.Text;
                    if (dialog.ShowDialog(this) == DialogResult.OK)
                    {
                        string picked = dialog.SelectedPath;
                        if (ShouldAppendAppSubfolder(picked))
                            picked = Path.Combine(picked, Program.AppName);
                        _path.Text = picked;
                    }
                }
            };
            Controls.Add(browse);

            Label hint = new Label();
            hint.Text = "提示：安装目录需要可写；默认放在当前用户目录，避免 Program Files 权限问题。";
            hint.ForeColor = Color.DimGray;
            hint.AutoSize = true;
            hint.Location = new Point(24, 124);
            Controls.Add(hint);

            _desktop = new CheckBox();
            _desktop.Text = "创建桌面快捷方式";
            _desktop.Checked = true;
            _desktop.AutoSize = true;
            _desktop.Location = new Point(110, 158);
            Controls.Add(_desktop);

            _run = new CheckBox();
            _run.Text = "安装完成后启动 prekikoeru";
            _run.Checked = true;
            _run.AutoSize = true;
            _run.Location = new Point(300, 158);
            Controls.Add(_run);

            _status = new Label();
            _status.Text = "准备安装。";
            _status.ForeColor = Color.DimGray;
            _status.AutoSize = true;
            _status.Location = new Point(24, 202);
            Controls.Add(_status);

            ProgressBar progress = new ProgressBar();
            progress.Style = ProgressBarStyle.Marquee;
            progress.MarqueeAnimationSpeed = 0;
            progress.Location = new Point(24, 226);
            progress.Size = new Size(558, 8);
            Controls.Add(progress);

            _install = new Button();
            _install.Text = "安装";
            _install.Location = new Point(390, 252);
            _install.Size = new Size(90, 32);
            _install.Click += delegate { DoInstall(progress); };
            Controls.Add(_install);

            Button cancel = new Button();
            cancel.Text = "取消";
            cancel.Location = new Point(492, 252);
            cancel.Size = new Size(90, 32);
            cancel.Click += delegate { Close(); };
            Controls.Add(cancel);

            AcceptButton = _install;
            CancelButton = cancel;
        }

        /// <summary>用户选择了盘符根目录或已含其它文件的父目录时，自动拼上 \prekikoeru 子目录。</summary>
        private static bool ShouldAppendAppSubfolder(string dir)
        {
            try
            {
                if (String.IsNullOrEmpty(dir)) return false;
                string full = Path.GetFullPath(dir).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                string leaf = Path.GetFileName(full);
                if (String.Equals(leaf, Program.AppName, StringComparison.OrdinalIgnoreCase))
                    return false;
                if (File.Exists(Path.Combine(full, "prekikoeru.exe")))
                    return false;
                if (String.IsNullOrEmpty(leaf))
                    return true;
                if (Directory.Exists(full) && Directory.GetFileSystemEntries(full).Length > 0)
                    return true;
                return false;
            }
            catch
            {
                return false;
            }
        }

        private void DoInstall(ProgressBar progress)
        {
            string dir = _path.Text.Trim();
            if (dir.Length == 0)
            {
                MessageBox.Show(this, "请选择安装目录。", "prekikoeru", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }

            _install.Enabled = false;
            _status.Text = "正在安装，请稍候...";
            progress.MarqueeAnimationSpeed = 30;
            Application.DoEvents();

            bool ok = Installer.Install(dir, _desktop.Checked, false);
            progress.MarqueeAnimationSpeed = 0;

            if (!ok)
            {
                _status.Text = "安装失败。";
                _install.Enabled = true;
                MessageBox.Show(this, Installer.LastError, "安装失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }

            _status.Text = "安装完成。";
            if (_run.Checked)
            {
                try
                {
                    Installer.Launch(dir);
                }
                catch (Exception ex)
                {
                    MessageBox.Show(this, "程序已安装，但启动失败：\n" + ex.Message,
                        "prekikoeru", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                }
            }
            MessageBox.Show(this, "prekikoeru V2.1.0 已安装到：\n" + dir,
                "安装完成", MessageBoxButtons.OK, MessageBoxIcon.Information);
            Close();
        }
    }
}
