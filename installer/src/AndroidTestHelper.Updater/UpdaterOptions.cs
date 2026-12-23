using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text.RegularExpressions;
using AndroidTestHelper.Update;

namespace AndroidTestHelper.Updater
{
    internal sealed class UpdaterOptions
    {
        private static readonly Regex VersionRegex = new Regex(
            @"^__version__\s*=\s*[""']([^""']+)[""']",
            RegexOptions.Multiline | RegexOptions.Compiled | RegexOptions.CultureInvariant);

        public bool Check;
        public bool Apply;
        public bool Uninstall;
        public bool Silent;
        public bool Relocated;
        public bool Help;
        public string ReportPath = "";
        public string InstallDirectory = "";
        public string CurrentVersion = "";
        public string ApiUrl = "";
        public List<int> ParentPids = new List<int>();

        public static UpdaterOptions Parse(string[] args)
        {
            UpdaterOptions options = new UpdaterOptions();
            for (int index = 0; index < args.Length; index++)
            {
                string token = (args[index] ?? "").Trim();
                if (token.Length == 0)
                {
                    continue;
                }
                string lower = token.ToLowerInvariant();
                if (lower == "--check")
                {
                    options.Check = true;
                }
                else if (lower == "--apply")
                {
                    options.Apply = true;
                }
                else if (lower == "--uninstall")
                {
                    options.Uninstall = true;
                }
                else if (lower == "--silent" || lower == "--quiet")
                {
                    options.Silent = true;
                }
                else if (lower == "--relocated")
                {
                    options.Relocated = true;
                }
                else if (lower == "--help" || lower == "-h" || lower == "/?")
                {
                    options.Help = true;
                }
                else if (lower.StartsWith("--report=", StringComparison.Ordinal))
                {
                    options.ReportPath = token.Substring(token.IndexOf('=') + 1).Trim('"');
                }
                else if (lower.StartsWith("--install-dir=", StringComparison.Ordinal)
                    || lower.StartsWith("--dir=", StringComparison.Ordinal))
                {
                    options.InstallDirectory = token.Substring(token.IndexOf('=') + 1).Trim('"');
                }
                else if (lower == "--install-dir" || lower == "--dir")
                {
                    index++;
                    if (index >= args.Length)
                    {
                        throw new UpdateException("После " + token + " не указана папка установки.");
                    }
                    options.InstallDirectory = (args[index] ?? "").Trim('"');
                }
                else if (lower.StartsWith("--current-version=", StringComparison.Ordinal))
                {
                    options.CurrentVersion = token.Substring(token.IndexOf('=') + 1).Trim('"');
                }
                else if (lower.StartsWith("--parent-pid=", StringComparison.Ordinal))
                {
                    AddPids(options, token.Substring(token.IndexOf('=') + 1));
                }
                else if (lower.StartsWith("--api-url=", StringComparison.Ordinal))
                {
                    options.ApiUrl = token.Substring(token.IndexOf('=') + 1).Trim('"');
                }
                else
                {
                    throw new UpdateException("Неизвестный параметр обновления: " + token);
                }
            }

            int modes = (options.Check ? 1 : 0) + (options.Apply ? 1 : 0) + (options.Uninstall ? 1 : 0);
            if (!options.Help && modes != 1)
            {
                throw new UpdateException(
                    "Укажите один режим: --check, --apply или --uninstall.");
            }
            if (!string.IsNullOrWhiteSpace(options.CurrentVersion))
            {
                SemVersion parsed;
                if (!SemVersion.TryParse(options.CurrentVersion, out parsed))
                {
                    throw new UpdateException(
                        "Некорректная текущая версия: " + options.CurrentVersion);
                }
                options.CurrentVersion = parsed.ToString();
            }
            if (!string.IsNullOrWhiteSpace(options.InstallDirectory)
                && options.InstallDirectory.IndexOf('"') >= 0)
            {
                throw new UpdateException("Путь установки содержит недопустимый символ кавычки.");
            }
            if (!string.IsNullOrWhiteSpace(options.ApiUrl))
            {
                Uri uri;
                if (!Uri.TryCreate(options.ApiUrl, UriKind.Absolute, out uri))
                {
                    throw new UpdateException("Некорректный адрес источника обновлений.");
                }
            }
            return options;
        }

        public string ResolveInstallDirectory(string exeDirectory)
        {
            if (!string.IsNullOrWhiteSpace(InstallDirectory))
            {
                return Path.GetFullPath(
                    Environment.ExpandEnvironmentVariables(InstallDirectory.Trim().Trim('"')))
                    .TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            }
            string exeRoot = Path.GetFullPath(exeDirectory);
            if (File.Exists(Path.Combine(exeRoot, UpdateConstants.InstallStateFileName)))
            {
                return exeRoot.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            }
            string registered = InstallRegistry.ReadInstallLocation();
            if (!string.IsNullOrWhiteSpace(registered))
            {
                return Path.GetFullPath(registered).TrimEnd(
                    Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            }
            return exeRoot.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
        }

        public string ResolveCurrentVersion(string installDirectory)
        {
            if (!string.IsNullOrWhiteSpace(CurrentVersion))
            {
                return SemVersion.Parse(CurrentVersion).ToString();
            }
            InstallState state = InstallState.TryRead(installDirectory);
            if (state != null && !string.IsNullOrWhiteSpace(state.Version))
            {
                SemVersion parsed;
                if (SemVersion.TryParse(state.Version, out parsed))
                {
                    return parsed.ToString();
                }
            }
            string source = Path.Combine(
                Path.Combine(installDirectory, "android_test_helper"), "__init__.py");
            try
            {
                if (File.Exists(source))
                {
                    string text = File.ReadAllText(source);
                    Match match = VersionRegex.Match(text);
                    SemVersion parsed;
                    if (match.Success && SemVersion.TryParse(match.Groups[1].Value, out parsed))
                    {
                        return parsed.ToString();
                    }
                }
            }
            catch
            {
                // Версия не определилась — сообщим вызывающему коду.
            }
            throw new UpdateException("Не удалось определить текущую версию приложения.");
        }

        private static void AddPids(UpdaterOptions options, string text)
        {
            foreach (string part in text.Split(new[] { ',', ';' }, StringSplitOptions.RemoveEmptyEntries))
            {
                int pid;
                if (!int.TryParse(part.Trim(), NumberStyles.None, CultureInfo.InvariantCulture, out pid)
                    || pid <= 0)
                {
                    throw new UpdateException("Некорректный идентификатор процесса: " + part);
                }
                options.ParentPids.Add(pid);
            }
        }
    }
}
