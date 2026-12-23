using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;

namespace AndroidTestHelper.Update
{
    /// <summary>
    /// Скачивает проверенный установщик и запускает его в тихом режиме.
    /// Установщик сам обновляет файлы, запускает приложение и удаляет старые версии.
    /// </summary>
    internal sealed class UpdateInstallerRunner
    {
        private readonly IReleaseClient _client;
        private readonly string _currentVersion;
        private readonly string _publicKeyXml;
        private readonly string _installDirectory;
        private readonly IList<int> _waitPids;

        public UpdateInstallerRunner(
            string currentVersion,
            string publicKeyXml,
            IReleaseClient client,
            string installDirectory,
            IList<int> waitPids)
        {
            if (string.IsNullOrWhiteSpace(installDirectory))
            {
                throw new ArgumentException("Не задана папка установки.", "installDirectory");
            }
            _currentVersion = currentVersion;
            _publicKeyXml = publicKeyXml;
            _client = client;
            _installDirectory = Path.GetFullPath(installDirectory).TrimEnd(
                Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            _waitPids = waitPids ?? new List<int>();
        }

        public UpdateCheckResult Run(Action<string, long, long> progress)
        {
            Report(progress, "Проверка подписанного обновления...", 0, 0);
            UpdateChecker checker = new UpdateChecker(_currentVersion, _publicKeyXml, _client);
            UpdateCheckResult result = checker.Check();
            if (!result.UpdateAvailable)
            {
                return result;
            }
            if (!Directory.Exists(_installDirectory))
            {
                throw new UpdateException(
                    "Папка установки не найдена: " + _installDirectory);
            }

            string tempDirectory = Path.Combine(
                Path.GetTempPath(),
                "AndroidTestHelper-update-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(tempDirectory);
            string setupPath = Path.Combine(tempDirectory, result.InstallerName);
            string logPath = Path.Combine(tempDirectory, "setup.log");

            Report(progress, "Скачивание обновления " + result.LatestVersion + "...", 0, 0);
            _client.DownloadFile(
                result.InstallerAsset,
                setupPath,
                UpdateConstants.MaxInstallerBytes,
                delegate(long current, long total)
                {
                    if (progress != null)
                    {
                        progress("Скачивание обновления " + result.LatestVersion + "...", current, total);
                    }
                });

            FileInfo downloaded = new FileInfo(setupPath);
            if (!downloaded.Exists
                || downloaded.Length != result.InstallerSize
                || !string.Equals(
                    SignatureVerifier.ComputeSha256(setupPath),
                    result.InstallerSha256,
                    StringComparison.OrdinalIgnoreCase))
            {
                throw new UpdateException(
                    "Скачанный установщик не прошёл проверку SHA-256. Обновление отменено.");
            }

            string arguments = BuildSetupArguments(result, logPath);
            Report(progress, "Установка обновления " + result.LatestVersion + "...", 0, 0);

            ProcessStartInfo start = new ProcessStartInfo();
            start.FileName = setupPath;
            start.Arguments = arguments;
            start.WorkingDirectory = tempDirectory;
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            start.WindowStyle = ProcessWindowStyle.Hidden;

            int exitCode;
            try
            {
                using (Process process = Process.Start(start))
                {
                    if (process == null)
                    {
                        throw new UpdateException("Не удалось запустить установщик обновления.");
                    }
                    process.WaitForExit();
                    exitCode = process.ExitCode;
                }
            }
            catch (UpdateException)
            {
                throw;
            }
            catch (Exception exception)
            {
                throw new UpdateException(
                    "Не удалось запустить установщик обновления: " + exception.Message, exception);
            }

            if (exitCode != 0)
            {
                string detail = ReadLogTail(logPath, 2000);
                string message = "Установщик обновления завершился с кодом "
                    + exitCode.ToString(CultureInfo.InvariantCulture) + ".";
                if (!string.IsNullOrWhiteSpace(detail))
                {
                    message += Environment.NewLine + Environment.NewLine + detail;
                }
                message += Environment.NewLine + "Журнал: " + logPath;
                throw new UpdateException(message);
            }

            try
            {
                Directory.Delete(tempDirectory, true);
            }
            catch
            {
                // Временная папка не мешает работе; её удалит система.
            }
            Report(progress, "Обновление установлено.", 1, 1);
            return result;
        }

        private string BuildSetupArguments(UpdateCheckResult result, string logPath)
        {
            StringBuilder builder = new StringBuilder();
            builder.Append("/silent /update /launch");
            builder.Append(" /dir=\"");
            builder.Append(Escape(_installDirectory));
            builder.Append("\"");
            builder.Append(" /log=\"");
            builder.Append(Escape(logPath));
            builder.Append("\"");
            builder.Append(" /version=\"");
            builder.Append(Escape(result.LatestVersion));
            builder.Append("\"");
            foreach (int pid in _waitPids)
            {
                if (pid > 0)
                {
                    builder.Append(" /wait-pid=");
                    builder.Append(pid.ToString(CultureInfo.InvariantCulture));
                }
            }
            return builder.ToString();
        }

        private static string Escape(string value)
        {
            if (value.IndexOf('"') >= 0)
            {
                throw new UpdateException("Путь содержит недопустимый символ кавычки.");
            }
            return value;
        }

        private static string ReadLogTail(string path, int maximum)
        {
            try
            {
                if (!File.Exists(path))
                {
                    return "";
                }
                string text = File.ReadAllText(path, Encoding.UTF8).Trim();
                if (text.Length > maximum)
                {
                    text = text.Substring(text.Length - maximum);
                }
                return text;
            }
            catch
            {
                return "";
            }
        }

        private static void Report(Action<string, long, long> progress, string message, long current, long total)
        {
            if (progress != null)
            {
                progress(message, current, total);
            }
        }
    }
}
