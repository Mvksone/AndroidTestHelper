using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;

namespace AndroidTestHelper.Update
{
    /// <summary>JSON-отчёт для Python-интерфейса приложения и диагностики.</summary>
    internal static class UpdateReport
    {
        public static string SuccessJson(UpdateCheckResult result)
        {
            Dictionary<string, object> root = new Dictionary<string, object>();
            root["schema"] = UpdateConstants.ManifestSchema;
            root["ok"] = true;
            root["update_available"] = result.UpdateAvailable;
            root["current_version"] = result.CurrentVersion ?? "";
            root["latest_version"] = result.LatestVersion ?? "";
            root["tag"] = result.Tag ?? "";
            root["published_at"] = result.PublishedAt ?? "";
            root["notes"] = result.Notes ?? "";
            Dictionary<string, object> installer = new Dictionary<string, object>();
            installer["name"] = result.InstallerName ?? "";
            installer["sha256"] = result.InstallerSha256 ?? "";
            installer["size"] = result.InstallerSize;
            root["installer"] = installer;
            return Serialize(root);
        }

        public static string ErrorJson(string error)
        {
            Dictionary<string, object> root = new Dictionary<string, object>();
            root["schema"] = UpdateConstants.ManifestSchema;
            root["ok"] = false;
            root["error"] = error ?? "Неизвестная ошибка обновления.";
            return Serialize(root);
        }

        public static void WriteFile(string path, string json)
        {
            if (string.IsNullOrWhiteSpace(path))
            {
                return;
            }
            string directory = Path.GetDirectoryName(Path.GetFullPath(path));
            if (!string.IsNullOrEmpty(directory))
            {
                Directory.CreateDirectory(directory);
            }
            File.WriteAllText(path, json, new UTF8Encoding(false));
        }

        private static string Serialize(Dictionary<string, object> root)
        {
            JavaScriptSerializer serializer = new JavaScriptSerializer();
            serializer.MaxJsonLength = 4 * 1024 * 1024;
            return serializer.Serialize(root);
        }
    }
}
