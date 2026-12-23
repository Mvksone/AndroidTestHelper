using System;
using System.Globalization;
using System.IO;
using Microsoft.Win32;

namespace AndroidTestHelper.Update
{
    internal sealed class InstallRecord
    {
        public string Version;
        public string InstallDirectory;
        public bool DesktopShortcut;
        public long EstimatedSizeBytes;
    }

    internal static class InstallRegistry
    {
        private const string UninstallKeyPath =
            @"Software\Microsoft\Windows\CurrentVersion\Uninstall\AndroidTestHelper";
        private const string ProductKeyPath = @"Software\AndroidTestHelper";

        public static string ReadInstallLocation()
        {
            using (RegistryKey key = Registry.CurrentUser.OpenSubKey(UninstallKeyPath))
            {
                if (key != null)
                {
                    string location = key.GetValue("InstallLocation") as string;
                    if (!string.IsNullOrWhiteSpace(location))
                    {
                        return location.Trim();
                    }
                }
            }
            using (RegistryKey key = Registry.CurrentUser.OpenSubKey(ProductKeyPath))
            {
                if (key != null)
                {
                    string location = key.GetValue("InstallDir") as string;
                    if (!string.IsNullOrWhiteSpace(location))
                    {
                        return location.Trim();
                    }
                }
            }
            return "";
        }

        public static string ReadVersion()
        {
            try
            {
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(UninstallKeyPath))
                {
                    if (key != null)
                    {
                        return (key.GetValue("DisplayVersion") as string) ?? "";
                    }
                }
            }
            catch
            {
                // Реестр недоступен — считаем, что версия неизвестна.
            }
            return "";
        }

        public static bool? ReadDesktopShortcutSetting()
        {
            try
            {
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(ProductKeyPath))
                {
                    if (key == null)
                    {
                        return null;
                    }
                    object value = key.GetValue("DesktopShortcut");
                    if (value == null)
                    {
                        return null;
                    }
                    return Convert.ToInt32(value, CultureInfo.InvariantCulture) != 0;
                }
            }
            catch
            {
                return null;
            }
        }

        public static void Write(InstallRecord record)
        {
            if (record == null)
            {
                throw new ArgumentNullException("record");
            }
            string installDirectory = Path.GetFullPath(record.InstallDirectory);
            string updater = Path.Combine(installDirectory, UpdateConstants.UpdaterExeName);
            string uninstall = "\"" + updater + "\" --uninstall --install-dir \""
                + installDirectory + "\"";
            string icon = Path.Combine(
                Path.Combine(Path.Combine(installDirectory, "assets")), "icon.ico");

            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(UninstallKeyPath))
            {
                if (key == null)
                {
                    throw new UpdateException("Не удалось создать запись об удалении программы.");
                }
                key.SetValue("DisplayName", UpdateConstants.ProductName, RegistryValueKind.String);
                key.SetValue("DisplayVersion", record.Version ?? "", RegistryValueKind.String);
                key.SetValue("Publisher", UpdateConstants.ProductName, RegistryValueKind.String);
                key.SetValue("InstallLocation", installDirectory, RegistryValueKind.String);
                key.SetValue("DisplayIcon", icon, RegistryValueKind.String);
                key.SetValue("UninstallString", uninstall, RegistryValueKind.String);
                key.SetValue("QuietUninstallString", uninstall + " --silent", RegistryValueKind.String);
                key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                key.SetValue("InstallDate", DateTime.Now.ToString("yyyyMMdd", CultureInfo.InvariantCulture),
                    RegistryValueKind.String);
                key.SetValue("EstimatedSize", (int)Math.Min(
                    int.MaxValue, Math.Max(0, record.EstimatedSizeBytes / 1024)),
                    RegistryValueKind.DWord);
                key.SetValue("URLInfoAbout",
                    "https://github.com/" + UpdateConstants.Repository, RegistryValueKind.String);
            }
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(ProductKeyPath))
            {
                if (key == null)
                {
                    throw new UpdateException("Не удалось сохранить настройки установки.");
                }
                key.SetValue("InstallDir", installDirectory, RegistryValueKind.String);
                key.SetValue("Version", record.Version ?? "", RegistryValueKind.String);
                key.SetValue("DesktopShortcut", record.DesktopShortcut ? 1 : 0, RegistryValueKind.DWord);
            }
        }

        public static void Remove()
        {
            Registry.CurrentUser.DeleteSubKeyTree(UninstallKeyPath, false);
            Registry.CurrentUser.DeleteSubKeyTree(ProductKeyPath, false);
        }
    }
}
