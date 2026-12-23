using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using AndroidTestHelper.Update;

namespace AndroidTestHelper.Updater
{
    internal static class Program
    {
        [STAThread]
        private static int Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException);

            UpdaterOptions options;
            try
            {
                options = UpdaterOptions.Parse(args);
            }
            catch (Exception exception)
            {
                MessageBox.Show(
                    exception.Message,
                    "Android Test Helper",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                return 1;
            }

            Application.ThreadException += delegate(object sender, ThreadExceptionEventArgs eventArgs)
            {
                MessageBox.Show(
                    eventArgs.Exception.Message,
                    "Ошибка обновления",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
            };

            if (options.Help)
            {
                ShowHelp();
                return 0;
            }

            string exeDirectory = Path.GetDirectoryName(
                Assembly.GetExecutingAssembly().Location);
            try
            {
                if (options.Apply)
                {
                    FillApplyContext(options, exeDirectory);
                    int relocated = RelocateIfNeeded(options, exeDirectory);
                    if (!options.Relocated)
                    {
                        return relocated;
                    }
                    return RunApply(options, exeDirectory);
                }
                if (options.Uninstall)
                {
                    if (string.IsNullOrWhiteSpace(options.InstallDirectory))
                    {
                        options.InstallDirectory = options.ResolveInstallDirectory(exeDirectory);
                    }
                    int relocated = RelocateIfNeeded(options, exeDirectory);
                    if (!options.Relocated)
                    {
                        return relocated;
                    }
                    return Uninstaller.Run(options, exeDirectory);
                }
                return RunCheck(options, exeDirectory);
            }
            catch (Exception exception)
            {
                if (!options.Silent)
                {
                    MessageBox.Show(
                        exception.Message,
                        "Android Test Helper",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error);
                }
                return 1;
            }
        }

        private static void FillApplyContext(UpdaterOptions options, string exeDirectory)
        {
            if (string.IsNullOrWhiteSpace(options.InstallDirectory))
            {
                options.InstallDirectory = options.ResolveInstallDirectory(exeDirectory);
            }
            if (string.IsNullOrWhiteSpace(options.CurrentVersion))
            {
                options.CurrentVersion = options.ResolveCurrentVersion(options.InstallDirectory);
            }
        }

        private static int RelocateIfNeeded(UpdaterOptions options, string exeDirectory)
        {
            if (options.Relocated)
            {
                return 0;
            }
            string source = Path.Combine(exeDirectory, UpdateConstants.UpdaterExeName);
            if (!File.Exists(source))
            {
                source = Assembly.GetExecutingAssembly().Location;
            }
            string tempDirectory = Path.Combine(
                Path.GetTempPath(),
                "AndroidTestHelper-updater-" + Guid.NewGuid().ToString("N"));
            try
            {
                Directory.CreateDirectory(tempDirectory);
                string copy = Path.Combine(
                    tempDirectory, Path.GetFileName(Assembly.GetExecutingAssembly().Location));
                File.Copy(Assembly.GetExecutingAssembly().Location, copy, true);
                File.SetAttributes(copy, FileAttributes.Normal);
                ProcessStartInfo start = new ProcessStartInfo();
                start.FileName = copy;
                start.Arguments = BuildRelocationArguments(options);
                start.WorkingDirectory = tempDirectory;
                start.UseShellExecute = false;
                start.CreateNoWindow = true;
                Process.Start(start);
                return 0;
            }
            catch (Exception exception)
            {
                if (!options.Silent)
                {
                    MessageBox.Show(
                        "Не удалось запустить обновление: " + exception.Message,
                        "Ошибка обновления",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error);
                }
                return 1;
            }
        }

        private static string BuildRelocationArguments(UpdaterOptions options)
        {
            StringBuilder builder = new StringBuilder();
            builder.Append(options.Apply ? "--apply" : "--uninstall");
            builder.Append(" --relocated");
            if (options.Silent)
            {
                builder.Append(" --silent");
            }
            AppendQuoted(builder, "--install-dir", options.InstallDirectory);
            if (options.Apply)
            {
                AppendQuoted(builder, "--current-version", options.CurrentVersion);
                foreach (int pid in options.ParentPids)
                {
                    builder.Append(" --parent-pid=");
                    builder.Append(pid.ToString(System.Globalization.CultureInfo.InvariantCulture));
                }
                if (!string.IsNullOrWhiteSpace(options.ApiUrl))
                {
                    AppendQuoted(builder, "--api-url", options.ApiUrl);
                }
            }
            return builder.ToString();
        }

        private static void AppendQuoted(StringBuilder builder, string name, string value)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                return;
            }
            if (value.IndexOf('"') >= 0)
            {
                throw new UpdateException("Параметр " + name + " содержит недопустимую кавычку.");
            }
            builder.Append(" ");
            builder.Append(name);
            builder.Append("=\"");
            builder.Append(value);
            builder.Append("\"");
        }

        private static int RunCheck(UpdaterOptions options, string exeDirectory)
        {
            try
            {
                string installDirectory = options.ResolveInstallDirectory(exeDirectory);
                string currentVersion = options.ResolveCurrentVersion(installDirectory);
                string publicKey = EmbeddedPublicKey.Load();
                UpdateChecker checker = new UpdateChecker(
                    currentVersion, publicKey, CreateClient(options));
                UpdateCheckResult result = checker.Check();
                if (!string.IsNullOrWhiteSpace(options.ReportPath))
                {
                    UpdateReport.WriteFile(
                        options.ReportPath, UpdateReport.SuccessJson(result));
                }
                else
                {
                    ShowCheckResult(result);
                }
                return 0;
            }
            catch (Exception exception)
            {
                if (!string.IsNullOrWhiteSpace(options.ReportPath))
                {
                    try
                    {
                        UpdateReport.WriteFile(
                            options.ReportPath, UpdateReport.ErrorJson(exception.Message));
                    }
                    catch
                    {
                        // Если отчёт не записан, сообщим об ошибке обычным способом.
                        MessageBox.Show(
                            exception.Message,
                            "Ошибка проверки обновлений",
                            MessageBoxButtons.OK,
                            MessageBoxIcon.Error);
                    }
                }
                else
                {
                    MessageBox.Show(
                        exception.Message,
                        "Ошибка проверки обновлений",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error);
                }
                return 2;
            }
        }

        private static IReleaseClient CreateClient(UpdaterOptions options)
        {
            if (string.IsNullOrWhiteSpace(options.ApiUrl))
            {
                return new GitHubReleaseClient();
            }
            return new GitHubReleaseClient(new Uri(options.ApiUrl));
        }

        private static void ShowCheckResult(UpdateCheckResult result)
        {
            if (!result.UpdateAvailable)
            {
                MessageBox.Show(
                    "Установлена последняя версия Android Test Helper (" + result.CurrentVersion + ").",
                    "Обновление приложения",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Information);
                return;
            }
            string notes = result.Notes ?? "";
            if (notes.Length > 1200)
            {
                notes = notes.Substring(0, 1200) + "…";
            }
            MessageBox.Show(
                "Доступна версия " + result.LatestVersion + " (установлена "
                + result.CurrentVersion + ")."
                + (notes.Length > 0 ? Environment.NewLine + Environment.NewLine + notes : "")
                + Environment.NewLine + Environment.NewLine
                + "Откройте приложение и нажмите «Обновить приложение».",
                "Обновление приложения",
                MessageBoxButtons.OK,
                MessageBoxIcon.Information);
        }

        private static int RunApply(UpdaterOptions options, string exeDirectory)
        {
            string installDirectory = options.InstallDirectory;
            if (string.IsNullOrWhiteSpace(installDirectory))
            {
                installDirectory = options.ResolveInstallDirectory(exeDirectory);
            }
            string currentVersion;
            string publicKey;
            IReleaseClient client;
            try
            {
                currentVersion = options.ResolveCurrentVersion(installDirectory);
                publicKey = EmbeddedPublicKey.Load();
                client = CreateClient(options);
                if (string.IsNullOrWhiteSpace(publicKey))
                {
                    throw new UpdateException("Открытый ключ обновления не задан.");
                }
            }
            catch (Exception exception)
            {
                MessageBox.Show(
                    exception.Message,
                    "Ошибка обновления",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                return 1;
            }

            int exitCode = 0;
            using (UpdaterProgressForm form = new UpdaterProgressForm())
            {
                form.Shown += delegate(object sender, EventArgs eventArgs)
                {
                    Thread thread = new Thread(delegate()
                    {
                        try
                        {
                            UpdateInstallerRunner runner = new UpdateInstallerRunner(
                                currentVersion,
                                publicKey,
                                client,
                                installDirectory,
                                options.ParentPids);
                            UpdateCheckResult result = runner.Run(form.ReportProgress);
                            form.BeginInvoke(new Action(delegate
                            {
                                if (result == null || !result.UpdateAvailable)
                                {
                                    try
                                    {
                                        ProductLauncher.Launch(installDirectory);
                                    }
                                    catch (Exception exception)
                                    {
                                        MessageBox.Show(
                                            form,
                                            "Обновление не требуется, но не удалось запустить приложение: "
                                            + exception.Message,
                                            "Обновление приложения",
                                            MessageBoxButtons.OK,
                                            MessageBoxIcon.Warning);
                                    }
                                }
                                form.Finish();
                            }));
                        }
                        catch (Exception exception)
                        {
                            try
                            {
                                form.BeginInvoke(new Action(delegate
                                {
                                    exitCode = 1;
                                    MessageBox.Show(
                                        form,
                                        exception.Message,
                                        "Не удалось обновить приложение",
                                        MessageBoxButtons.OK,
                                        MessageBoxIcon.Error);
                                    form.Finish();
                                }));
                            }
                            catch
                            {
                                // Форма уже закрыта.
                            }
                        }
                    });
                    thread.IsBackground = true;
                    try
                    {
                        thread.SetApartmentState(ApartmentState.STA);
                    }
                    catch
                    {
                        // Квартира потока не критична для загрузки.
                    }
                    thread.Start();
                };
                Application.Run(form);
            }
            return exitCode;
        }

        private static void ShowHelp()
        {
            MessageBox.Show(
                "AndroidTestHelper.Updater — проверка и установка обновлений.\r\n\r\n"
                + "--check --report=<файл> — проверить обновления и записать JSON-отчёт\r\n"
                + "--apply --install-dir=<папка> — скачать и установить обновление\r\n"
                + "--uninstall --install-dir=<папка> [--silent] — удалить программу\r\n"
                + "--current-version=<версия> — текущая версия для проверки\r\n"
                + "--parent-pid=<id> — дождаться завершения процесса приложения\r\n"
                + "--api-url=<адрес> — локальный источник для тестирования\r\n",
                "Android Test Helper",
                MessageBoxButtons.OK,
                MessageBoxIcon.Information);
        }
    }
}
