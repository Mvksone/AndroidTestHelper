using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;
using AndroidTestHelper.Update;

namespace AndroidTestHelper.Installer
{
    internal sealed class InstallOutcome
    {
        public string Version = "";
        public string InstallDirectory = "";
        public bool Launched;
        public List<string> Warnings = new List<string>();
    }

    internal sealed class InstallerEngine
    {
        private readonly InstallerOptions _options;
        private readonly SetupLogger _log;
        private readonly Action<string, long, long> _progress;

        public InstallerEngine(
            InstallerOptions options,
            SetupLogger log,
            Action<string, long, long> progress)
        {
            _options = options;
            _log = log;
            _progress = progress;
        }

        public InstallOutcome Run()
        {
            _log.Info("Начало установки. Режим: " + (_options.UpdateMode ? "обновление" : "установка")
                + ", тихий: " + _options.Silent);
            string payloadVersion = PayloadPackage.ReadVersion();
            _log.Info("Версия встроенного приложения: " + payloadVersion);
            if (!string.IsNullOrWhiteSpace(_options.ExpectedVersion)
                && !string.Equals(
                    _options.ExpectedVersion, payloadVersion, StringComparison.OrdinalIgnoreCase))
            {
                throw new UpdateException(
                    "Версия установщика (" + payloadVersion + ") не совпадает с ожидаемой ("
                    + _options.ExpectedVersion + "). Обновление отменено.");
            }

            string installDirectory = _options.ResolveInstallDirectory();
            ValidateInstallDirectory(installDirectory);
            _log.Info("Папка установки: " + installDirectory);

            WaitForPassedProcesses(installDirectory);
            List<string> running = FindRunningProcesses(installDirectory);
            if (running.Count > 0)
            {
                throw new UpdateException(
                    "Приложение запущено. Закройте его и повторите установку. "
                    + "Запущенные процессы: " + string.Join(", ", running.ToArray()));
            }

            InstallState previousState = InstallState.TryRead(installDirectory);
            InstallRecord previousRecord = CapturePreviousRecord(installDirectory);
            bool desktopExisted = ProductShortcuts.Exists(ProductShortcuts.DesktopPath());
            bool desktopShortcut = _options.DesktopSpecified
                ? _options.DesktopShortcut
                : ResolveDesktopShortcut(previousRecord, desktopExisted);
            bool launch = _options.Launch;

            string stagingRoot = Path.Combine(
                Path.GetTempPath(), "AndroidTestHelper-setup-" + Guid.NewGuid().ToString("N"));
            string stagingFiles = Path.Combine(stagingRoot, "files");
            string backupRoot = Path.Combine(stagingRoot, "backup");
            InstallFileTransaction transaction = null;
            long estimatedBytes = 0;
            List<string> warnings = new List<string>();
            try
            {
                Directory.CreateDirectory(stagingRoot);
                Report("Распаковка файлов приложения...", 0, 1);
                List<string> newFiles = PayloadPackage.ExtractTo(stagingFiles, _progress);
                _log.Info("Распаковано файлов: " + newFiles.Count.ToString(CultureInfo.InvariantCulture));
                ValidatePayload(stagingFiles);
                Directory.CreateDirectory(installDirectory);
                transaction = new InstallFileTransaction(installDirectory, backupRoot);

                int index = 0;
                foreach (string relative in newFiles)
                {
                    index++;
                    string source = Path.Combine(stagingFiles, relative.Replace('/', Path.DirectorySeparatorChar));
                    estimatedBytes += new FileInfo(source).Length;
                    transaction.ApplyFile(source, relative);
                    Report(
                        "Установка файлов: " + (index.ToString(CultureInfo.InvariantCulture)
                            + " из " + newFiles.Count.ToString(CultureInfo.InvariantCulture)),
                        index,
                        newFiles.Count);
                }

                if (previousState != null)
                {
                    HashSet<string> currentSet = new HashSet<string>(
                        newFiles, StringComparer.OrdinalIgnoreCase);
                    foreach (string oldFile in previousState.Files)
                    {
                        if (string.Equals(
                            oldFile, UpdateConstants.InstallStateFileName,
                            StringComparison.OrdinalIgnoreCase))
                        {
                            continue;
                        }
                        if (!currentSet.Contains(oldFile))
                        {
                            transaction.DeleteFile(oldFile);
                        }
                    }
                }

                InstallState state = new InstallState();
                state.Version = payloadVersion;
                state.InstalledAt = DateTime.UtcNow.ToString("o", CultureInfo.InvariantCulture);
                state.Files = newFiles;
                string stateSource = Path.Combine(stagingRoot, UpdateConstants.InstallStateFileName);
                File.WriteAllText(stateSource, state.ToJson(), new UTF8Encoding(false));
                transaction.ApplyFile(stateSource, UpdateConstants.InstallStateFileName);

                transaction.Commit();
                transaction = null;
                _log.Info("Файлы установлены успешно.");
            }
            catch (Exception exception)
            {
                List<string> rollbackErrors = new List<string>();
                if (transaction != null)
                {
                    List<string> fileErrors = transaction.Rollback();
                    rollbackErrors.AddRange(fileErrors);
                }
                _log.Error(exception.ToString());
                foreach (string rollbackError in rollbackErrors)
                {
                    _log.Error("Ошибка отката: " + rollbackError);
                }
                if (rollbackErrors.Count > 0)
                {
                    _log.Error("Резервные копии сохранены: " + stagingRoot);
                }
                else
                {
                    TryDeleteDirectory(stagingRoot);
                }

                if (exception is UpdateException)
                {
                    UpdateException updateException = (UpdateException)exception;
                    string message = updateException.Message;
                    if (rollbackErrors.Count > 0)
                    {
                        message += Environment.NewLine
                            + "Откат выполнен не полностью; резервные копии: " + stagingRoot;
                    }
                    throw new UpdateException(message, exception);
                }
                throw new UpdateException(
                    "Ошибка установки: " + exception.Message
                    + (rollbackErrors.Count > 0
                        ? Environment.NewLine + "Откат выполнен не полностью; резервные копии: " + stagingRoot
                        : ""),
                    exception);
            }

            Report("Создание ярлыков...", 0, 1);
            try
            {
                ProductShortcuts.Create(ProductShortcuts.StartMenuPath(), installDirectory);
            }
            catch (Exception exception)
            {
                string warning = "Не удалось создать ярлык в меню «Пуск»: " + exception.Message;
                warnings.Add(warning);
                _log.Warn(warning);
            }
            if (desktopShortcut)
            {
                try
                {
                    ProductShortcuts.Create(ProductShortcuts.DesktopPath(), installDirectory);
                }
                catch (Exception exception)
                {
                    string warning = "Не удалось создать ярлык на рабочем столе: " + exception.Message;
                    warnings.Add(warning);
                    _log.Warn(warning);
                }
            }
            else
            {
                ProductShortcuts.Delete(ProductShortcuts.DesktopPath());
            }

            Report("Регистрация программы...", 0, 1);
            try
            {
                InstallRecord record = new InstallRecord();
                record.Version = payloadVersion;
                record.InstallDirectory = installDirectory;
                record.DesktopShortcut = desktopShortcut;
                record.EstimatedSizeBytes = estimatedBytes;
                InstallRegistry.Write(record);
            }
            catch (Exception exception)
            {
                string warning = "Не удалось зарегистрировать программу для удаления: "
                    + exception.Message;
                warnings.Add(warning);
                _log.Warn(warning);
            }

            TryDeleteDirectory(stagingRoot);

            InstallOutcome outcome = new InstallOutcome();
            outcome.Version = payloadVersion;
            outcome.InstallDirectory = installDirectory;
            outcome.Warnings = warnings;

            Report("Установка завершена.", 1, 1);
            _log.Info("Установка завершена. Версия: " + payloadVersion);
            if (launch)
            {
                try
                {
                    LaunchApplication(installDirectory);
                    outcome.Launched = true;
                    _log.Info("Приложение запущено.");
                }
                catch (Exception exception)
                {
                    outcome.Warnings.Add(
                        "Приложение установлено, но не удалось его запустить: " + exception.Message);
                    _log.Warn(outcome.Warnings[outcome.Warnings.Count - 1]);
                }
            }
            return outcome;
        }

        private static void ValidateInstallDirectory(string installDirectory)
        {
            if (string.IsNullOrWhiteSpace(installDirectory))
            {
                throw new UpdateException("Не задана папка установки.");
            }
            string root = Path.GetPathRoot(installDirectory);
            if (!string.IsNullOrEmpty(root)
                && string.Equals(
                    installDirectory.TrimEnd(Path.DirectorySeparatorChar),
                    root.TrimEnd(Path.DirectorySeparatorChar),
                    StringComparison.OrdinalIgnoreCase))
            {
                throw new UpdateException("Нельзя установить приложение в корень диска.");
            }
            if (File.Exists(installDirectory))
            {
                throw new UpdateException("Путь установки занят файлом: " + installDirectory);
            }
            string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            if (!string.IsNullOrEmpty(windows)
                && (PathSafety.IsInside(windows, installDirectory)
                    || string.Equals(
                        installDirectory.TrimEnd(Path.DirectorySeparatorChar),
                        windows.TrimEnd(Path.DirectorySeparatorChar),
                        StringComparison.OrdinalIgnoreCase)))
            {
                throw new UpdateException("Нельзя установить приложение в папку Windows.");
            }
        }

        private static void ValidatePayload(string stagingFiles)
        {
            string[] required = new[]
            {
                "app.py",
                Path.Combine("android_test_helper", "__init__.py"),
                Path.Combine("runtime", "pythonw.exe"),
                Path.Combine("android_test_helper", "gui.py")
            };
            foreach (string file in required)
            {
                string path = PathSafety.CombineInside(stagingFiles, file);
                if (!File.Exists(path))
                {
                    throw new UpdateException("Во встроенном архиве нет обязательного файла: " + file);
                }
            }
        }

        private void WaitForPassedProcesses(string installDirectory)
        {
            List<int> pids = new List<int>(_options.WaitPids);
            if (pids.Count == 0)
            {
                return;
            }
            Stopwatch elapsed = Stopwatch.StartNew();
            foreach (int pid in pids)
            {
                if (pid <= 0 || pid == Process.GetCurrentProcess().Id)
                {
                    continue;
                }
                while (true)
                {
                    Process process = null;
                    try
                    {
                        process = Process.GetProcessById(pid);
                    }
                    catch (ArgumentException)
                    {
                        break;
                    }
                    catch
                    {
                        break;
                    }
                    try
                    {
                        string path = "";
                        try
                        {
                            path = process.MainModule.FileName;
                        }
                        catch
                        {
                            path = "";
                        }
                        if (!string.IsNullOrEmpty(path)
                            && !PathSafety.IsInside(installDirectory, path))
                        {
                            break;
                        }
                        int remaining = (int)Math.Max(0, 60000 - elapsed.ElapsedMilliseconds);
                        if (remaining == 0 || !process.WaitForExit(remaining))
                        {
                            throw new UpdateException(
                                "Приложение не завершилось за 60 секунд. "
                                + "Закройте его и повторите обновление.");
                        }
                        _log.Info("Процесс " + pid.ToString(CultureInfo.InvariantCulture) + " завершился.");
                        break;
                    }
                    finally
                    {
                        process.Dispose();
                    }
                }
            }
        }

        private static List<string> FindRunningProcesses(string installDirectory)
        {
            List<string> running = new List<string>();
            int currentPid = Process.GetCurrentProcess().Id;
            Process[] processes;
            try
            {
                processes = Process.GetProcesses();
            }
            catch
            {
                return running;
            }
            foreach (Process process in processes)
            {
                try
                {
                    if (process.Id == currentPid)
                    {
                        continue;
                    }
                    string path;
                    try
                    {
                        path = process.MainModule.FileName;
                    }
                    catch
                    {
                        continue;
                    }
                    if (!string.IsNullOrEmpty(path) && PathSafety.IsInside(installDirectory, path))
                    {
                        string name = "";
                        try
                        {
                            name = process.ProcessName + ".exe";
                        }
                        catch
                        {
                            name = "process";
                        }
                        running.Add(
                            name + " (PID " + process.Id.ToString(CultureInfo.InvariantCulture) + ")");
                    }
                }
                finally
                {
                    process.Dispose();
                }
            }
            return running;
        }

        private bool ResolveDesktopShortcut(InstallRecord previousRecord, bool desktopShortcutExisted)
        {
            if (_options.DesktopSpecified)
            {
                return _options.DesktopShortcut;
            }
            if (previousRecord != null)
            {
                return previousRecord.DesktopShortcut;
            }
            bool? stored = InstallRegistry.ReadDesktopShortcutSetting();
            if (stored.HasValue)
            {
                return stored.Value;
            }
            return desktopShortcutExisted;
        }

        private static InstallRecord CapturePreviousRecord(string installDirectory)
        {
            string location = InstallRegistry.ReadInstallLocation();
            if (string.IsNullOrWhiteSpace(location))
            {
                return null;
            }
            InstallRecord record = new InstallRecord();
            record.Version = InstallRegistry.ReadVersion();
            record.InstallDirectory = location;
            bool? desktop = InstallRegistry.ReadDesktopShortcutSetting();
            record.DesktopShortcut = desktop.HasValue ? desktop.Value : false;
            record.EstimatedSizeBytes = 0;
            return record;
        }

        private static void LaunchApplication(string installDirectory)
        {
            ProductLauncher.Launch(installDirectory);
        }

        private void Report(string message, long current, long total)
        {
            if (_progress != null)
            {
                _progress(message, current, total);
            }
        }

        private static void TryDeleteDirectory(string path)
        {
            try
            {
                if (Directory.Exists(path))
                {
                    Directory.Delete(path, true);
                }
            }
            catch
            {
                // Временная папка; её удалит система.
            }
        }
    }
}
