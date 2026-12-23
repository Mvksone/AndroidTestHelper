using System;
using System.IO;
using System.Runtime.InteropServices;

namespace AndroidTestHelper.Update
{
    internal static class ProductShortcuts
    {
        public const string ShortcutFileName = "Android Test Helper.lnk";

        public static string StartMenuPath()
        {
            string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
            if (string.IsNullOrWhiteSpace(programs))
            {
                throw new UpdateException("Не удалось определить папку меню «Пуск».");
            }
            return Path.Combine(programs, ShortcutFileName);
        }

        public static string DesktopPath()
        {
            string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            if (string.IsNullOrWhiteSpace(desktop))
            {
                throw new UpdateException("Не удалось определить папку рабочего стола.");
            }
            return Path.Combine(desktop, ShortcutFileName);
        }

        public static bool Exists(string path)
        {
            try
            {
                return File.Exists(path);
            }
            catch
            {
                return false;
            }
        }

        public static void Create(string path, string installDirectory)
        {
            string directory = Path.GetDirectoryName(path);
            if (!string.IsNullOrEmpty(directory))
            {
                Directory.CreateDirectory(directory);
            }
            string python = Path.Combine(
                Path.Combine(installDirectory, "runtime"), "pythonw.exe");
            string app = Path.Combine(installDirectory, "app.py");
            if (!File.Exists(python) || !File.Exists(app))
            {
                throw new UpdateException("В установленных файлах нет запускаемого приложения.");
            }
            string icon = Path.Combine(
                Path.Combine(installDirectory, "assets"), "icon.ico");

            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            if (shellType == null)
            {
                throw new UpdateException("В системе недоступен Windows Script Host для создания ярлыка.");
            }
            object shell = null;
            object shortcut = null;
            try
            {
                shell = Activator.CreateInstance(shellType);
                if (shell == null)
                {
                    throw new UpdateException("Не удалось создать объект Windows Script Host.");
                }
                shortcut = shellType.InvokeMember(
                    "CreateShortcut",
                    System.Reflection.BindingFlags.InvokeMethod,
                    null,
                    shell,
                    new object[] { path });
                if (shortcut == null)
                {
                    throw new UpdateException("Не удалось создать ярлык.");
                }
                Type shortcutType = shortcut.GetType();
                SetComProperty(shortcutType, shortcut, "TargetPath", python);
                SetComProperty(shortcutType, shortcut, "Arguments", "-E -s -B \"" + app + "\"");
                SetComProperty(shortcutType, shortcut, "WorkingDirectory", installDirectory);
                if (File.Exists(icon))
                {
                    SetComProperty(shortcutType, shortcut, "IconLocation", icon + ",0");
                }
                SetComProperty(shortcutType, shortcut, "Description", UpdateConstants.ProductName);
                shortcutType.InvokeMember(
                    "Save", System.Reflection.BindingFlags.InvokeMethod, null, shortcut, null);
            }
            catch (UpdateException)
            {
                throw;
            }
            catch (Exception exception)
            {
                throw new UpdateException("Не удалось создать ярлык: " + exception.Message, exception);
            }
            finally
            {
                if (shortcut != null && Marshal.IsComObject(shortcut))
                {
                    Marshal.FinalReleaseComObject(shortcut);
                }
                if (shell != null && Marshal.IsComObject(shell))
                {
                    Marshal.FinalReleaseComObject(shell);
                }
            }
        }

        public static void Delete(string path)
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
                // Ярлык не критичен для работы приложения.
            }
        }

        private static void SetComProperty(Type type, object target, string name, string value)
        {
            type.InvokeMember(
                name,
                System.Reflection.BindingFlags.SetProperty,
                null,
                target,
                new object[] { value });
        }
    }
}
