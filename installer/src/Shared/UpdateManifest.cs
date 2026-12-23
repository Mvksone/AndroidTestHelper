using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;

namespace AndroidTestHelper.Update
{
    /// <summary>Содержимое подписанного манифеста update.json.</summary>
    internal sealed class UpdateManifest
    {
        private static readonly Regex Sha256Regex = new Regex(
            "^[0-9a-fA-F]{64}$",
            RegexOptions.Compiled | RegexOptions.CultureInvariant);

        public int Schema;
        public string Product;
        public string Version;
        public string Tag;
        public string PublishedAt;
        public string Notes;
        public string InstallerName;
        public string InstallerSha256;
        public long InstallerSize;
        public SemVersion ParsedVersion;

        public static UpdateManifest Parse(byte[] jsonBytes)
        {
            if (jsonBytes == null || jsonBytes.Length == 0)
            {
                throw new UpdateException("Манифест обновления пуст.");
            }
            if (jsonBytes.Length > UpdateConstants.MaxManifestBytes)
            {
                throw new UpdateException("Манифест обновления слишком большой.");
            }

            string text;
            try
            {
                text = new UTF8Encoding(false, true).GetString(jsonBytes);
            }
            catch (DecoderFallbackException exception)
            {
                throw new UpdateException("Манифест обновления повреждён: неверная кодировка.", exception);
            }

            Dictionary<string, object> root = ParseObject(text, "манифест обновления");
            UpdateManifest manifest = new UpdateManifest();
            manifest.Schema = (int)RequireLong(root, "schema");
            if (manifest.Schema != UpdateConstants.ManifestSchema)
            {
                throw new UpdateException(
                    "Неподдерживаемая версия манифеста обновления: " + manifest.Schema);
            }
            manifest.Product = RequireString(root, "product");
            if (manifest.Product != UpdateConstants.Product)
            {
                throw new UpdateException(
                    "Манифест относится к другому приложению: " + manifest.Product);
            }

            manifest.Version = RequireString(root, "version");
            SemVersion version;
            if (!SemVersion.TryParse(manifest.Version, out version))
            {
                throw new UpdateException("В манифесте указана некорректная версия: " + manifest.Version);
            }
            manifest.ParsedVersion = version;
            manifest.Version = version.ToString();

            manifest.Tag = RequireString(root, "tag");
            SemVersion tagVersion;
            if (!SemVersion.TryParse(manifest.Tag, out tagVersion) || !tagVersion.Equals(version))
            {
                throw new UpdateException(
                    "Тег " + manifest.Tag + " не соответствует версии " + manifest.Version + ".");
            }

            manifest.PublishedAt = OptionalString(root, "published_at");
            manifest.Notes = OptionalString(root, "notes");
            if (manifest.Notes.Length > 64 * 1024)
            {
                throw new UpdateException("Описание обновления слишком большое.");
            }

            Dictionary<string, object> installer = RequireObject(root, "installer");
            manifest.InstallerName = RequireString(installer, "name");
            ValidateInstallerName(manifest.InstallerName);
            manifest.InstallerSha256 = RequireString(installer, "sha256").ToLowerInvariant();
            if (!Sha256Regex.IsMatch(manifest.InstallerSha256))
            {
                throw new UpdateException("В манифесте указана некорректная сумма SHA-256 установщика.");
            }
            manifest.InstallerSize = RequireLong(installer, "size");
            if (manifest.InstallerSize <= 0 || manifest.InstallerSize > UpdateConstants.MaxInstallerBytes)
            {
                throw new UpdateException("В манифесте указан недопустимый размер установщика.");
            }
            return manifest;
        }

        private static void ValidateInstallerName(string name)
        {
            if (string.IsNullOrWhiteSpace(name) || name.Length > 255)
            {
                throw new UpdateException("В манифесте не указано имя установщика.");
            }
            if (name.IndexOf('/') >= 0 || name.IndexOf('\\') >= 0 || name.IndexOf(':') >= 0
                || name == "." || name == ".."
                || name.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0)
            {
                throw new UpdateException("В манифесте указано недопустимое имя установщика.");
            }
            if (!name.EndsWith(".exe", StringComparison.OrdinalIgnoreCase))
            {
                throw new UpdateException("Установщик обновления должен быть файлом .exe.");
            }
        }

        internal static Dictionary<string, object> ParseObject(string text, string what)
        {
            try
            {
                JavaScriptSerializer serializer = new JavaScriptSerializer();
                serializer.MaxJsonLength = (int)UpdateConstants.MaxManifestBytes;
                Dictionary<string, object> root = serializer.DeserializeObject(text) as Dictionary<string, object>;
                if (root == null)
                {
                    throw new UpdateException("Некорректный формат данных: " + what + ".");
                }
                return root;
            }
            catch (UpdateException)
            {
                throw;
            }
            catch (Exception exception)
            {
                throw new UpdateException("Не удалось разобрать " + what + ": " + exception.Message, exception);
            }
        }

        internal static string RequireString(Dictionary<string, object> source, string key)
        {
            object value;
            if (!source.TryGetValue(key, out value))
            {
                throw new UpdateException("В данных отсутствует поле «" + key + "».");
            }
            string text = value as string;
            if (string.IsNullOrWhiteSpace(text))
            {
                throw new UpdateException("Поле «" + key + "» не заполнено.");
            }
            return text.Trim();
        }

        internal static string OptionalString(Dictionary<string, object> source, string key)
        {
            object value;
            if (!source.TryGetValue(key, out value) || value == null)
            {
                return "";
            }
            string text = value as string;
            return text == null ? "" : text.Trim();
        }

        internal static long RequireLong(Dictionary<string, object> source, string key)
        {
            object value;
            if (!source.TryGetValue(key, out value) || value == null)
            {
                throw new UpdateException("В данных отсутствует числовое поле «" + key + "».");
            }
            try
            {
                if (value is int)
                {
                    return (int)value;
                }
                if (value is long)
                {
                    return (long)value;
                }
                if (value is decimal)
                {
                    return Convert.ToInt64((decimal)value, CultureInfo.InvariantCulture);
                }
                if (value is double)
                {
                    double number = (double)value;
                    if (number != Math.Truncate(number))
                    {
                        throw new UpdateException("Поле «" + key + "» должно быть целым числом.");
                    }
                    return Convert.ToInt64(number, CultureInfo.InvariantCulture);
                }
                return Convert.ToInt64(value, CultureInfo.InvariantCulture);
            }
            catch (UpdateException)
            {
                throw;
            }
            catch (Exception)
            {
                throw new UpdateException("Поле «" + key + "» должно быть числом.");
            }
        }

        internal static Dictionary<string, object> RequireObject(Dictionary<string, object> source, string key)
        {
            object value;
            if (!source.TryGetValue(key, out value))
            {
                throw new UpdateException("В данных отсутствует раздел «" + key + "».");
            }
            Dictionary<string, object> nested = value as Dictionary<string, object>;
            if (nested == null)
            {
                throw new UpdateException("Раздел «" + key + "» имеет неверный формат.");
            }
            return nested;
        }
    }
}
