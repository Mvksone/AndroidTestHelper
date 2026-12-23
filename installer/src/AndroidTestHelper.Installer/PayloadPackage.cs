using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Text.RegularExpressions;
using AndroidTestHelper.Update;

namespace AndroidTestHelper.Installer
{
    /// <summary>Встроенный ZIP с файлами приложения и переносимым Python.</summary>
    internal static class PayloadPackage
    {
        public const string ResourceName = "AndroidTestHelper.Installer.payload.zip";
        private const long MaxExtractedBytes = 1024L * 1024L * 1024L;
        private const int MaxEntryCount = 100000;

        private static readonly Regex VersionRegex = new Regex(
            @"^__version__\s*=\s*[""']([^""']+)[""']",
            RegexOptions.Multiline | RegexOptions.Compiled | RegexOptions.CultureInvariant);

        public static string ReadVersion()
        {
            using (Stream resource = OpenResource())
            using (ZipArchive archive = new ZipArchive(resource, ZipArchiveMode.Read))
            {
                ZipArchiveEntry entry = archive.GetEntry("android_test_helper/__init__.py");
                if (entry == null)
                {
                    throw new UpdateException("Во встроенном архиве нет файлов приложения.");
                }
                string text;
                using (Stream source = entry.Open())
                using (StreamReader reader = new StreamReader(source, Encoding.UTF8, true))
                {
                    text = reader.ReadToEnd();
                }
                Match match = VersionRegex.Match(text);
                SemVersion version;
                if (!match.Success || !SemVersion.TryParse(match.Groups[1].Value, out version))
                {
                    throw new UpdateException("Не удалось определить версию встроенного приложения.");
                }
                return version.ToString();
            }
        }

        public static List<string> ExtractTo(
            string destination,
            Action<string, long, long> progress)
        {
            if (string.IsNullOrWhiteSpace(destination))
            {
                throw new ArgumentException("Не задана папка для распаковки.", "destination");
            }
            string root = Path.GetFullPath(destination);
            Directory.CreateDirectory(root);

            List<string> files = new List<string>();
            HashSet<string> seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            long totalBytes = 0;
            using (Stream resource = OpenResource())
            using (ZipArchive archive = new ZipArchive(resource, ZipArchiveMode.Read))
            {
                int count = archive.Entries.Count;
                if (count > MaxEntryCount)
                {
                    throw new UpdateException("Встроенный архив содержит слишком много файлов.");
                }
                long processed = 0;
                int index = 0;
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    index++;
                    string name = entry.FullName.Replace('\\', '/');
                    if (name.Length == 0 || name.EndsWith("/", StringComparison.Ordinal))
                    {
                        continue;
                    }
                    if (!seen.Add(name))
                    {
                        throw new UpdateException("Встроенный архив содержит повторяющийся файл: " + name);
                    }
                    string target = PathSafety.CombineInside(root, name);
                    string directory = Path.GetDirectoryName(target);
                    if (!string.IsNullOrEmpty(directory))
                    {
                        Directory.CreateDirectory(directory);
                    }
                    totalBytes += entry.Length;
                    if (totalBytes > MaxExtractedBytes)
                    {
                        throw new UpdateException("Встроенный архив приложения слишком большой.");
                    }

                    long written = 0;
                    try
                    {
                        using (Stream source = entry.Open())
                        using (FileStream output = new FileStream(
                            target, FileMode.CreateNew, FileAccess.Write, FileShare.None, 128 * 1024))
                        {
                            byte[] buffer = new byte[128 * 1024];
                            int read;
                            while ((read = source.Read(buffer, 0, buffer.Length)) > 0)
                            {
                                written += read;
                                if (processed + written > MaxExtractedBytes)
                                {
                                    throw new UpdateException("Встроенный архив приложения слишком большой.");
                                }
                                output.Write(buffer, 0, read);
                            }
                            output.Flush(true);
                        }
                    }
                    catch (UpdateException)
                    {
                        throw;
                    }
                    catch (Exception exception)
                    {
                        throw new UpdateException(
                            "Не удалось распаковать файл " + name + ": " + exception.Message, exception);
                    }

                    processed += written;
                    files.Add(name);
                    if (progress != null)
                    {
                        progress("Распаковка файлов приложения...", index, count);
                    }
                }
            }
            if (files.Count == 0)
            {
                throw new UpdateException("Встроенный архив приложения пуст.");
            }
            files.Sort(StringComparer.OrdinalIgnoreCase);
            return files;
        }

        private static Stream OpenResource()
        {
            Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(ResourceName);
            if (stream == null)
            {
                throw new UpdateException("Установщик собран без встроенного архива приложения.");
            }
            return stream;
        }
    }
}
