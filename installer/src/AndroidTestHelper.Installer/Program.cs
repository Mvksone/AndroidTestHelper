using System;
using System.IO;
using System.Windows.Forms;
using AndroidTestHelper.Update;

namespace AndroidTestHelper.Installer
{
    internal static class Program
    {
        [STAThread]
        private static int Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException);

            InstallerOptions options;
            try
            {
                options = InstallerOptions.Parse(args);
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

            string logPath = string.IsNullOrWhiteSpace(options.LogPath)
                ? Path.Combine(Path.GetTempPath(), "AndroidTestHelper-setup.log")
                : options.LogPath;
            SetupLogger log = new SetupLogger(logPath);
            log.Start("Запуск установщика");

            Application.ThreadException += delegate(object sender, System.Threading.ThreadExceptionEventArgs eventArgs)
            {
                log.Error(eventArgs.Exception.ToString());
                if (!options.Silent)
                {
                    MessageBox.Show(
                        eventArgs.Exception.Message,
                        "Ошибка установщика",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error);
                }
            };

            if (options.Help)
            {
                if (!options.Silent)
                {
                    ShowHelp();
                }
                return 0;
            }

            try
            {
                string version = PayloadPackage.ReadVersion();
                if (options.Silent)
                {
                    InstallerEngine engine = new InstallerEngine(
                        options,
                        log,
                        delegate(string message, long current, long total)
                        {
                            if (message != null)
                            {
                                log.Info(message);
                            }
                        });
                    engine.Run();
                    return 0;
                }

                using (InstallerForm form = new InstallerForm(options, log, version))
                {
                    Application.Run(form);
                    return form.ExitCodeValue;
                }
            }
            catch (Exception exception)
            {
                log.Error(exception.ToString());
                if (!options.Silent)
                {
                    MessageBox.Show(
                        exception.Message,
                        "Ошибка установки",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error);
                }
                return 1;
            }
        }

        private static void ShowHelp()
        {
            MessageBox.Show(
                "Android Test Helper Setup " + "\r\n\r\n"
                + "/silent — установка без окна\r\n"
                + "/dir=<папка> — папка установки\r\n"
                + "/update — обновление установленной версии\r\n"
                + "/launch или /nolaunch — запускать ли приложение\r\n"
                + "/desktop или /nodesktop — ярлык на рабочем столе\r\n"
                + "/wait-pid=<id> — дождаться завершения процесса приложения\r\n"
                + "/version=<версия> — ожидаемая версия встроенного архива\r\n"
                + "/log=<файл> — журнал установки",
                "Android Test Helper",
                MessageBoxButtons.OK,
                MessageBoxIcon.Information);
        }
    }
}
