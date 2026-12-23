using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using AndroidTestHelper.Update;

namespace AndroidTestHelper.Installer
{
    internal sealed class InstallerOptions
    {
        public bool Silent;
        public bool UpdateMode;
        public bool Launch;
        public bool LaunchSpecified;
        public bool DesktopShortcut;
        public bool DesktopSpecified;
        public string InstallDirectory = "";
        public string LogPath = "";
        public string ExpectedVersion = "";
        public bool Help;
        public List<int> WaitPids = new List<int>();

        public static InstallerOptions Parse(string[] args)
        {
            InstallerOptions options = new InstallerOptions();
            for (int index = 0; index < args.Length; index++)
            {
                string token = (args[index] ?? "").Trim();
                if (token.Length == 0)
                {
                    continue;
                }
                string lower = token.ToLowerInvariant();
                if (lower == "/?" || lower == "/help" || lower == "--help" || lower == "-h")
                {
                    options.Help = true;
                }
                else if (lower == "/silent" || lower == "/quiet" || lower == "/s"
                    || lower == "--silent" || lower == "--quiet")
                {
                    options.Silent = true;
                }
                else if (lower == "/update" || lower == "--update")
                {
                    options.UpdateMode = true;
                }
                else if (lower == "/launch" || lower == "--launch")
                {
                    options.Launch = true;
                    options.LaunchSpecified = true;
                }
                else if (lower == "/nolaunch" || lower == "--no-launch")
                {
                    options.Launch = false;
                    options.LaunchSpecified = true;
                }
                else if (lower == "/desktop" || lower == "--desktop")
                {
                    options.DesktopShortcut = true;
                    options.DesktopSpecified = true;
                }
                else if (lower == "/nodesktop" || lower == "--no-desktop")
                {
                    options.DesktopShortcut = false;
                    options.DesktopSpecified = true;
                }
                else if (lower == "/dir" || lower == "--dir" || lower == "/install-dir"
                    || lower == "--install-dir")
                {
                    index++;
                    if (index >= args.Length)
                    {
                        throw new UpdateException("После " + token + " не указана папка установки.");
                    }
                    options.InstallDirectory = args[index] ?? "";
                }
                else if (lower.StartsWith("/dir=", StringComparison.Ordinal)
                    || lower.StartsWith("--dir=", StringComparison.Ordinal)
                    || lower.StartsWith("/install-dir=", StringComparison.Ordinal)
                    || lower.StartsWith("--install-dir=", StringComparison.Ordinal))
                {
                    options.InstallDirectory = token.Substring(token.IndexOf('=') + 1);
                }
                else if (lower.StartsWith("/log=", StringComparison.Ordinal)
                    || lower.StartsWith("--log=", StringComparison.Ordinal))
                {
                    options.LogPath = token.Substring(token.IndexOf('=') + 1);
                }
                else if (lower.StartsWith("/version=", StringComparison.Ordinal)
                    || lower.StartsWith("--version=", StringComparison.Ordinal))
                {
                    options.ExpectedVersion = token.Substring(token.IndexOf('=') + 1);
                }
                else if (lower.StartsWith("/wait-pid=", StringComparison.Ordinal)
                    || lower.StartsWith("--wait-pid=", StringComparison.Ordinal))
                {
                    AddPids(options, token.Substring(token.IndexOf('=') + 1));
                }
                else
                {
                    throw new UpdateException("Неизвестный параметр установщика: " + token);
                }
            }
            options.Validate();
            return options;
        }

        public void Validate()
        {
            if (!string.IsNullOrWhiteSpace(InstallDirectory)
                && InstallDirectory.IndexOf('"') >= 0)
            {
                throw new UpdateException("Путь установки содержит недопустимый символ кавычки.");
            }
            if (!string.IsNullOrWhiteSpace(ExpectedVersion))
            {
                SemVersion parsed;
                if (!SemVersion.TryParse(ExpectedVersion, out parsed))
                {
                    throw new UpdateException("Некорректная ожидаемая версия: " + ExpectedVersion);
                }
                ExpectedVersion = parsed.ToString();
            }
        }

        private static void AddPids(InstallerOptions options, string text)
        {
            foreach (string part in text.Split(new[] { ',', ';' }, StringSplitOptions.RemoveEmptyEntries))
            {
                int pid;
                if (!int.TryParse(part.Trim(), NumberStyles.None, CultureInfo.InvariantCulture, out pid)
                    || pid <= 0)
                {
                    throw new UpdateException("Некорректный идентификатор процесса: " + part);
                }
                options.WaitPids.Add(pid);
            }
        }

        public string ResolveInstallDirectory()
        {
            string value = InstallDirectory;
            if (string.IsNullOrWhiteSpace(value))
            {
                value = InstallRegistry.ReadInstallLocation();
            }
            if (string.IsNullOrWhiteSpace(value))
            {
                value = Path.Combine(
                    Path.Combine(
                        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                        "Programs"),
                    "AndroidTestHelper");
            }
            value = Environment.ExpandEnvironmentVariables(value.Trim().Trim('"'));
            return Path.GetFullPath(value).TrimEnd(
                Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
        }
    }
}
