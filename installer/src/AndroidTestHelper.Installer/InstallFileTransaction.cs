using System;
using System.Collections.Generic;
using System.IO;
using AndroidTestHelper.Update;

namespace AndroidTestHelper.Installer
{
    /// <summary>Замена файлов с резервными копиями и откатом при ошибке.</summary>
    internal sealed class InstallFileTransaction
    {
        private sealed class Entry
        {
            public string Relative;
            public string Destination;
            public string Backup;
            public bool Existed;
            public bool DeleteOnly;
        }

        private readonly string _installRoot;
        private readonly string _backupRoot;
        private readonly Dictionary<string, Entry> _entries =
            new Dictionary<string, Entry>(StringComparer.OrdinalIgnoreCase);
        private readonly List<Entry> _order = new List<Entry>();

        public InstallFileTransaction(string installRoot, string backupRoot)
        {
            _installRoot = Path.GetFullPath(installRoot);
            _backupRoot = Path.GetFullPath(backupRoot);
        }

        public void ApplyFile(string sourcePath, string relative)
        {
            if (!File.Exists(sourcePath))
            {
                throw new UpdateException("Не найден файл для установки: " + sourcePath);
            }
            string normalized = Normalize(relative);
            if (_entries.ContainsKey(normalized))
            {
                throw new UpdateException("Файл " + normalized + " устанавливается дважды.");
            }
            string destination = PathSafety.CombineInside(_installRoot, normalized);
            if (Directory.Exists(destination))
            {
                throw new UpdateException(
                    "Не удалось заменить «" + normalized + "»: путь занят папкой.");
            }
            int length = destination.Length;
            string suffix = "." + Guid.NewGuid().ToString("N").Substring(0, 8) + ".ath-new";
            string temporary = destination.Substring(0, length - Path.GetFileName(destination).Length)
                + Path.GetFileName(destination) + suffix;
            string backup = "";
            bool existed = File.Exists(destination);
            try
            {
                if (existed)
                {
                    backup = BackupExisting(destination, normalized);
                    File.SetAttributes(destination, FileAttributes.Normal);
                }
                string directory = Path.GetDirectoryName(destination);
                if (!string.IsNullOrEmpty(directory))
                {
                    Directory.CreateDirectory(directory);
                }
                File.Copy(sourcePath, temporary, false);
                File.SetAttributes(temporary, FileAttributes.Normal);
                if (existed)
                {
                    File.Replace(temporary, destination, null, true);
                }
                else
                {
                    File.Move(temporary, destination);
                }
            }
            catch (UpdateException)
            {
                TryDelete(temporary);
                throw;
            }
            catch (Exception exception)
            {
                TryDelete(temporary);
                throw new UpdateException(
                    "Не удалось установить файл " + normalized + ": " + exception.Message, exception);
            }

            Entry entry = new Entry();
            entry.Relative = normalized;
            entry.Destination = destination;
            entry.Backup = backup;
            entry.Existed = existed;
            _entries.Add(normalized, entry);
            _order.Add(entry);
        }

        public void DeleteFile(string relative)
        {
            string normalized = Normalize(relative);
            if (_entries.ContainsKey(normalized))
            {
                throw new UpdateException("Файл " + normalized + " уже обработан.");
            }
            string destination = PathSafety.CombineInside(_installRoot, normalized);
            if (!File.Exists(destination))
            {
                return;
            }
            string backup;
            try
            {
                backup = BackupExisting(destination, normalized);
                File.SetAttributes(destination, FileAttributes.Normal);
                File.Delete(destination);
            }
            catch (UpdateException)
            {
                throw;
            }
            catch (Exception exception)
            {
                throw new UpdateException(
                    "Не удалось удалить устаревший файл " + normalized + ": " + exception.Message, exception);
            }
            Entry entry = new Entry();
            entry.Relative = normalized;
            entry.Destination = destination;
            entry.Backup = backup;
            entry.Existed = true;
            entry.DeleteOnly = true;
            _entries.Add(normalized, entry);
            _order.Add(entry);
        }

        public List<string> Rollback()
        {
            List<string> errors = new List<string>();
            for (int index = _order.Count - 1; index >= 0; index--)
            {
                Entry entry = _order[index];
                try
                {
                    if (entry.Existed && !string.IsNullOrEmpty(entry.Backup) && File.Exists(entry.Backup))
                    {
                        string directory = Path.GetDirectoryName(entry.Destination);
                        if (!string.IsNullOrEmpty(directory))
                        {
                            Directory.CreateDirectory(directory);
                        }
                        if (File.Exists(entry.Destination))
                        {
                            File.SetAttributes(entry.Destination, FileAttributes.Normal);
                        }
                        File.Copy(entry.Backup, entry.Destination, true);
                    }
                    else if (!entry.Existed && File.Exists(entry.Destination))
                    {
                        File.SetAttributes(entry.Destination, FileAttributes.Normal);
                        File.Delete(entry.Destination);
                    }
                }
                catch (Exception exception)
                {
                    errors.Add(entry.Relative + ": " + exception.Message);
                }
            }
            _entries.Clear();
            _order.Clear();
            return errors;
        }

        public void Commit()
        {
            _entries.Clear();
            _order.Clear();
            try
            {
                if (Directory.Exists(_backupRoot))
                {
                    Directory.Delete(_backupRoot, true);
                }
            }
            catch
            {
                // Резервные копии лежат во временной папке и не мешают установке.
            }
        }

        private string BackupExisting(string destination, string relative)
        {
            string backup = PathSafety.CombineInside(_backupRoot, relative);
            string directory = Path.GetDirectoryName(backup);
            if (!string.IsNullOrEmpty(directory))
            {
                Directory.CreateDirectory(directory);
            }
            File.Copy(destination, backup, true);
            File.SetAttributes(backup, FileAttributes.Normal);
            return backup;
        }

        private static string Normalize(string relative)
        {
            if (string.IsNullOrWhiteSpace(relative))
            {
                throw new UpdateException("Пустой путь файла.");
            }
            string normalized = relative.Replace('\\', '/').Trim('/');
            if (normalized.Length == 0)
            {
                throw new UpdateException("Недопустимый путь файла: " + relative);
            }
            return normalized;
        }

        private static void TryDelete(string path)
        {
            try
            {
                if (File.Exists(path))
                {
                    File.SetAttributes(path, FileAttributes.Normal);
                    File.Delete(path);
                }
            }
            catch
            {
                // Временный файл; ошибка удаления не должна скрывать основную.
            }
        }
    }
}
