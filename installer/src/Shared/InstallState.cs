using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;

namespace AndroidTestHelper.Update
{
    /// <summary>Служебные сведения установленной копии (install.json).</summary>
    internal sealed class InstallState
    {
        public string Version = "";
        public string InstalledAt = "";
        public List<string> Files = new List<string>();

        public static InstallState TryRead(string installDirectory)
        {
            string path = Path.Combine(
                installDirectory, UpdateConstants.InstallStateFileName);
            try
            {
                if (!File.Exists(path))
                {
                    return null;
                }
                string text = File.ReadAllText(path, Encoding.UTF8);
                JavaScriptSerializer serializer = new JavaScriptSerializer();
                serializer.MaxJsonLength = 4 * 1024 * 1024;
                Dictionary<string, object> root =
                    serializer.DeserializeObject(text) as Dictionary<string, object>;
                if (root == null)
                {
                    return null;
                }
                object schemaValue;
                if (!root.TryGetValue("schema", out schemaValue)
                    || Convert.ToInt32(schemaValue, System.Globalization.CultureInfo.InvariantCulture)
                        != UpdateConstants.ManifestSchema)
                {
                    return null;
                }
                InstallState state = new InstallState();
                object version;
                if (root.TryGetValue("version", out version) && version != null)
                {
                    state.Version = Convert.ToString(
                        version, System.Globalization.CultureInfo.InvariantCulture);
                }
                object installedAt;
                if (root.TryGetValue("installed_at", out installedAt) && installedAt != null)
                {
                    state.InstalledAt = Convert.ToString(
                        installedAt, System.Globalization.CultureInfo.InvariantCulture);
                }
                object files;
                if (root.TryGetValue("files", out files))
                {
                    object[] items = files as object[];
                    if (items != null)
                    {
                        foreach (object item in items)
                        {
                            string file = item as string;
                            if (!string.IsNullOrWhiteSpace(file))
                            {
                                state.Files.Add(file);
                            }
                        }
                    }
                }
                return state;
            }
            catch
            {
                return null;
            }
        }

        public string ToJson()
        {
            Dictionary<string, object> root = new Dictionary<string, object>();
            root["schema"] = UpdateConstants.ManifestSchema;
            root["product"] = UpdateConstants.Product;
            root["version"] = Version;
            root["installed_at"] = InstalledAt;
            root["files"] = Files.ToArray();
            JavaScriptSerializer serializer = new JavaScriptSerializer();
            serializer.MaxJsonLength = 4 * 1024 * 1024;
            return serializer.Serialize(root);
        }
    }
}
