using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Windows.Forms;
using AndroidTestHelper.Update;

namespace AndroidTestHelper.Updater
{
    internal static class Uninstaller
    {
        public static int Run(UpdaterOptions options, string exeDirectory)
        {
            string installDirectory = options.ResolveInstallDirectory(exeDirectory);
            bool registered = !string.IsNullOrWhiteSpace(InstallRegistry.ReadInstallLocation());
            if (!Directory.Exists(installDirectory) && !registered)
            {
                if (!options.Silent)
                {
                    MessageBox.Show(
                        "Android Test Helper не установлен.",
                        "Удаление",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Information);
                }
                return 0;
            }
            if (IsUnsafeDirectory(installDirectory))
            {
                return Fail(options, "Не удалось определить безопасную папку установки.");
            }
            if (!options.Silent)
            {
                DialogResult answer = MessageBox.Show(
                    "Удалить Android Test Helper и его ярлыки?\\n\\n"
                    + "Настройки в профиле пользователя и созданные отчёты останутся на диске.",
                    "Удаление Android Test Helper",
                    MessageBoxButtons.YesNo,
                    MessageBoxIcon.Question,
                    MessageBoxDefaultButton.Button2);
                if (answer != DialogResult.Yes)
                {
                    return 0;
                }
            }

            if (Directory.Exists(installDirectory))
            {
                List<string> running = FindRunningProcesses(installDirectory);
                if (running.Count > 0)
                {
                    return Fail(
                        options,
                        "Приложение запущено. Закройте его и повторите удаление. "
                        + "Запущенные процессы: " + string.Join(", ", running.ToArray()));
                }
            }

            List<string> errors = new List<string>();
            if (Directory.Exists(installDirectory))
            {
                RemoveInstalledFiles(installDirectory, errors);
                RemoveCacheDirectories(installDirectory, errors);
                RemoveEmptyDirectories(installDirectory);
                TryDeleteEmptyRoot(installDirectory);
            }
            if (errors.Count > 0)
            {
                return Fail(
                    options,
                    "Не удалось удалить часть файлов: " + Environment.NewLine
                    + string.Join(Environment.NewLine, errors.ToArray())
                    + Environment.NewLine
                    + "Закройте все окна приложения и повторите удаление.");
            }

            ProductShortcuts.Delete(ProductShortcuts.StartMenuPath());
            ProductShortcuts.Delete(ProductShortcuts.DesktopPath());
            try
            {
                InstallRegistry.Remove();
            }
            catch (Exception exception)
            {
                return Fail(options, "Не удалось удалить запись об установленной программе: "
                    + exception.Message);
            }

            string leftovers = "";
            if (Directory.Exists(installDirectory)
                && Directory.GetFileSystemEntries(installDirectory).Length > 0)
            {
                leftovers = " Папка " + installDirectory
                    + " содержит файлы, созданные не установщиком; они оставлены без изменений.";
            }
            if (!options.Silent)
            {
                MessageBox.Show(
                    "Android Test Helper удалён." + leftovers,
                    "Удаление завершено",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Information);
            }
            return 0;
        }

        private static int Fail(UpdaterOptions options, string message)
        {
            if (!options.Silent)
            {
                MessageBox.Show(
                    message,
                    "Ошибка удаления",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
            }
            return 1;
        }

        private static void RemoveInstalledFiles(string installDirectory, List<string> errors)
        {
            InstallState state = InstallState.TryRead(installDirectory);
            if (state != null)
            {
                foreach (string relative in state.Files)
                {
                    if (string.Equals(
                        relative, UpdateConstants.InstallStateFileName,
                        StringComparison.OrdinalIgnoreCase))
                    {
                        continue;
                    }
                    try
                    {
                        string path = PathSafety.CombineInside(installDirectory, relative);
                        if (File.Exists(path))
                        {
                            File.SetAttributes(path, FileAttributes.Normal);
                            File.Delete(path);
                        }
                    }
                    catch (Exception exception)
                    {
                        errors.Add(relative + ": " + exception.Message);
                    }
                }
            }
            else
            {
                RemoveFallbackFiles(installDirectory, errors);
            }
            try
            {
                string statePath = Path.Combine(
                    installDirectory, UpdateConstants.InstallStateFileName);
                if (File.Exists(statePath))
                {
                    File.SetAttributes(statePath, FileAttributes.Normal);
                    File.Delete(statePath);
                }
            }
            catch (Exception exception)
            {
                errors.Add(UpdateConstants.InstallStateFileName + ": " + exception.Message);
            }
        }

        private static void RemoveFallbackFiles(string installDirectory, List<string> errors)
        {
            string[] directories = new[]
            {
                "runtime", "android_test_helper", "assets", "android_helper"
            };
            foreach (string name in directories)
            {
                string path = Path.Combine(installDirectory, name);
                if (Directory.Exists(path))
                {
                    try
                    {
                        Directory.Delete(path, true);
                    }
                    catch (Exception exception)
                    {
                        errors.Add(name + ": " + exception.Message);
                    }
                }
            }
            string[] files = new[]
            {
                "app.py", "README.md", "LICENSE", "run.bat",
                UpdateConstants.UpdaterExeName, UpdateConstants.InstallerExeName,
                UpdateConstants.UpdaterExeName + ".config"
            };
            foreach (string name in files)
            {
                string path = Path.Combine(installDirectory, name);
                if (File.Exists(path))
                {
                    try
                    {
                        File.SetAttributes(path, FileAttributes.Normal);
                        File.Delete(path);
                    }
                    catch (Exception exception)
                    {
                        errors.Add(name + ": " + exception.Message);
                    }
                }
            }
        }

        private static void RemoveCacheDirectories(string installDirectory, List<string> errors)
        {
            DirectoryInfo root = new DirectoryInfo(installDirectory);
            if (!root.Exists)
            {
                return;
            }
            RemoveNamedDirectories(root, "__pycache__", errors);
        }

        private static void RemoveNamedDirectories(
            DirectoryInfo parent,
            string name,
            List<string> errors)
        {
            DirectoryInfo[] children;
            try
            {
                children = parent.GetDirectories();
            }
            catch
            {
                return;
            }
            foreach (DirectoryInfo child in children)
            {
                if ((child.Attributes & FileAttributes.ReparsePoint) != 0)
                {
                    continue;
                }
                if (string.Equals(child.Name, name, StringComparison.OrdinalIgnoreCase))
                {
                    try
                    {
                        child.Delete(true);
                    }
                    catch (Exception exception)
                    {
                        errors.Add(child.FullName + ": " + exception.Message);
                    }
                    continue;
                }
                RemoveNamedDirectories(child, name, errors);
            }
        }

        private static void RemoveEmptyDirectories(string installDirectory)
        {
            DirectoryInfo root = new DirectoryInfo(installDirectory);
            if (!root.Exists)
            {
                return;
            }
            RemoveEmptyChildren(root);
        }

        private static void TryDeleteEmptyRoot(string installDirectory)
        {
            try
            {
                if (Directory.Exists(installDirectory)
                    && Directory.GetFileSystemEntries(installDirectory).Length == 0)
                {
                    Directory.Delete(installDirectory, false);
                }
            }
            catch
            {
                // Папка занята или содержит чужие файлы.
            }
        }

        private static void RemoveEmptyChildren(DirectoryInfo parent)
        {
            DirectoryInfo[] children;
            try
            {
                children = parent.GetDirectories();
            }
            catch
            {
                return;
            }
            foreach (DirectoryInfo child in children)
            {
                if ((child.Attributes & FileAttributes.ReparsePoint) != 0)
                {
                    continue;
                }
                RemoveEmptyChildren(child);
                try
                {
                    if (child.GetFileSystemInfos().Length == 0)
                    {
                        child.Delete(false);
                    }
                }
                catch
                {
                    // Непустая или занятая папка остаётся.
                }
            }
        }

        private static List<string> FindRunningProcesses(string installDirectory)
        {
            List<string> running = new List<string>();
            int current = Process.GetCurrentProcess().Id;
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
                    if (process.Id == current)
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
                        running.Add(
                            process.ProcessName + " (PID "
                            + process.Id.ToString(CultureInfo.InvariantCulture) + ")");
                    }
                }
                finally
                {
                    process.Dispose();
                }
            }
            return running;
        }

        private static bool IsUnsafeDirectory(string directory)
        {
            if (string.IsNullOrWhiteSpace(directory))
            {
                return true;
            }
            string root = Path.GetPathRoot(directory);
            string trimmed = directory.TrimEnd(
                Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            if (!string.IsNullOrEmpty(root)
                && string.Equals(
                    trimmed,
                    root.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar),
                    StringComparison.OrdinalIgnoreCase))
            {
                return true;
            }
            string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            if (!string.IsNullOrEmpty(windows))
            {
                string windowsTrimmed = windows.TrimEnd(
                    Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                if (string.Equals(trimmed, windowsTrimmed, StringComparison.OrdinalIgnoreCase)
                    || PathSafety.IsInside(windows, directory))
                {
                    return true;
                }
            }
            return false;
        }
    }
}
