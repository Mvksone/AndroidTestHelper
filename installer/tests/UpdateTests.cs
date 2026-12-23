using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;
using AndroidTestHelper.Installer;
using AndroidTestHelper.Update;

namespace AndroidTestHelper.Tests
{
    internal sealed class FakeReleaseClient : IReleaseClient
    {
        private readonly ReleaseInfo _release;
        private readonly Dictionary<string, byte[]> _files;

        public FakeReleaseClient(ReleaseInfo release, Dictionary<string, byte[]> files)
        {
            _release = release;
            _files = files;
        }

        public ReleaseInfo GetLatestRelease()
        {
            return _release;
        }

        public byte[] DownloadBytes(ReleaseAsset asset, long maxBytes)
        {
            byte[] data;
            if (!_files.TryGetValue(asset.Name, out data))
            {
                throw new UpdateException("Тестовый файл не найден: " + asset.Name);
            }
            if (maxBytes > 0 && data.Length > maxBytes)
            {
                throw new UpdateException("Тестовый файл слишком большой.");
            }
            return data;
        }

        public void DownloadFile(ReleaseAsset asset, string destination, long maxBytes, Action<long, long> progress)
        {
            throw new NotSupportedException();
        }
    }

    internal static class Program
    {
        private static int _failed;
        private static int _passed;

        private static int Main()
        {
            Run("Семантические версии", delegate
            {
                SemVersion first = SemVersion.Parse("v1.2.3");
                SemVersion second = SemVersion.Parse("1.2.4");
                Equal("1.2.3", first.ToString(), "каноническая версия");
                True(first.CompareTo(second) < 0, "сравнение версий");
                True(second.CompareTo(first) > 0, "обратное сравнение");
                True(!SemVersion.TryParse("1.2", out first), "отказ для неполной версии");
                True(!SemVersion.TryParse("main", out first), "отказ для тега ветки");
            });

            Run("Безопасные пути", delegate
            {
                string root = Path.Combine(Path.GetTempPath(), "ath-root");
                string ok = PathSafety.CombineInside(root, "runtime/pythonw.exe");
                True(ok.StartsWith(Path.GetFullPath(root), StringComparison.OrdinalIgnoreCase), "обычный путь");
                Throws(delegate { PathSafety.CombineInside(root, "../outside.txt"); }, "..");
                Throws(delegate { PathSafety.CombineInside(root, "C:\\outside.txt"); }, "недопустимый путь");
                Throws(delegate { PathSafety.CombineInside(root, "file.txt:stream"); }, "недопустимый путь");
            });

            Run("Разбор манифеста", delegate
            {
                string publicKey;
                byte[] signature;
                byte[] manifestBytes = SignedManifest(
                    "1.2.3", "v1.2.3", "AndroidTestHelper-Setup-1.2.3.exe",
                    SignatureVerifier.ComputeSha256(new byte[] { 1, 2, 3 }), 3, "Описание",
                    out publicKey, out signature);
                UpdateManifest manifest = UpdateManifest.Parse(manifestBytes);
                Equal("1.2.3", manifest.Version, "версия");
                Equal("1.2.3", manifest.Tag.TrimStart('v'), "тег");
                Equal("Описание", manifest.Notes, "описание");
                Equal("3", manifest.InstallerSize.ToString(CultureInfo.InvariantCulture), "размер");

                string bad = Encoding.UTF8.GetString(manifestBytes).Replace(
                    "\"schema\":1", "\"schema\":2");
                Throws(delegate { UpdateManifest.Parse(Encoding.UTF8.GetBytes(bad)); }, "манифест");

                string missing = Encoding.UTF8.GetString(manifestBytes).Replace(
                    "AndroidTestHelper-Setup-1.2.3.exe", "../outside.exe");
                Throws(delegate { UpdateManifest.Parse(Encoding.UTF8.GetBytes(missing)); }, "установщик");

                string hash = Encoding.UTF8.GetString(manifestBytes).Replace(
                    manifest.InstallerSha256, new string('z', 64));
                Throws(delegate { UpdateManifest.Parse(Encoding.UTF8.GetBytes(hash)); }, "SHA-256");
            });

            Run("RSA-PSS (SHA-256) подпись", delegate
            {
                byte[] data = Encoding.UTF8.GetBytes("payload");
                string publicKey;
                byte[] signature;
                SignData(data, out publicKey, out signature);
                SignatureVerifier.VerifyPssSha256(data, signature, publicKey);
                byte[] tampered = (byte[])data.Clone();
                tampered[0] ^= 0x01;
                Throws(delegate { SignatureVerifier.VerifyPssSha256(tampered, signature, publicKey); }, "подпис");

                byte[] badBase64 = Encoding.ASCII.GetBytes("не base64");
                Throws(delegate { SignatureVerifier.DecodeSignatureText(badBase64); }, "подпис");
            });

            Run("SHA-256", delegate
            {
                string temp = Path.Combine(
                    TestDirectory(), "ath-sha-" + Guid.NewGuid().ToString("N"));
                try
                {
                    File.WriteAllText(temp, "abc", new UTF8Encoding(false));
                    Equal(
                        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
                        SignatureVerifier.ComputeSha256(temp),
                        "SHA-256 файла");
                }
                finally
                {
                    try { File.Delete(temp); } catch { }
                }
            });

            Run("Проверка обновления", delegate
            {
                Fixture fixture = CreateFixture("1.2.3", "v1.2.3", "2.0.0");
                UpdateChecker checker = new UpdateChecker("1.0.0", fixture.PublicKey, fixture.Client);
                UpdateCheckResult result = checker.Check();
                True(result.UpdateAvailable, "обновление доступно");
                Equal("1.2.3", result.LatestVersion, "новая версия");
                Equal("v1.2.3", result.Tag, "тег");
                Equal("Описание", result.Notes, "текст");
                Equal("AndroidTestHelper-Setup-1.2.3.exe", result.InstallerName, "имя установщика");
                Equal("64", fixture.InstallerSha256.Length.ToString(CultureInfo.InvariantCulture), "длина SHA-256");
            });

            Run("Нет обновления", delegate
            {
                Fixture fixture = CreateFixture("1.2.3", "v1.2.3", "2.0.0");
                UpdateChecker checker = new UpdateChecker("2.0.0", fixture.PublicKey, fixture.Client);
                UpdateCheckResult result = checker.Check();
                True(!result.UpdateAvailable, "обновление не нужно");
                Equal("1.2.3", result.LatestVersion, "последняя версия");
            });

            Run("Подделанный манифест", delegate
            {
                Fixture fixture = CreateFixture("1.2.3", "v1.2.3", "2.0.0");
                Dictionary<string, byte[]> files = fixture.Files;
                byte[] manifest = files["update.json"];
                byte[] tampered = Encoding.UTF8.GetBytes(
                    Encoding.UTF8.GetString(manifest).Replace("Описание", "Подмена!"));
                files["update.json"] = tampered;
                UpdateChecker checker = new UpdateChecker("1.0.0", fixture.PublicKey, fixture.Client);
                Throws(delegate { checker.Check(); }, "подпис");
            });

            Run("Чужой тег релиза", delegate
            {
                Fixture fixture = CreateFixture("1.2.3", "v1.3.0", "2.0.0");
                UpdateChecker checker = new UpdateChecker("1.0.0", fixture.PublicKey, fixture.Client);
                Throws(delegate { checker.Check(); }, "тег");
            });

            Run("Несовпадение размера установщика", delegate
            {
                Fixture fixture = CreateFixture("1.2.3", "v1.2.3", "2.0.0");
                fixture.Release.Assets[2].Size = 1;
                UpdateChecker checker = new UpdateChecker("1.0.0", fixture.PublicKey, fixture.Client);
                Throws(delegate { checker.Check(); }, "Размер");
            });

            Run("Отсутствует подпись", delegate
            {
                Fixture fixture = CreateFixture("1.2.3", "v1.2.3", "2.0.0");
                fixture.Release.Assets.RemoveAt(1);
                UpdateChecker checker = new UpdateChecker("1.0.0", fixture.PublicKey, fixture.Client);
                Throws(delegate { checker.Check(); }, "update.json.sig");
            });

            Run("JSON-отчёт", delegate
            {
                Fixture fixture = CreateFixture("1.2.3", "v1.2.3", "2.0.0");
                UpdateChecker checker = new UpdateChecker("1.0.0", fixture.PublicKey, fixture.Client);
                string json = UpdateReport.SuccessJson(checker.Check());
                JavaScriptSerializer serializer = new JavaScriptSerializer();
                Dictionary<string, object> root =
                    serializer.DeserializeObject(json) as Dictionary<string, object>;
                True(root != null, "JSON разобран");
                True((bool)root["ok"], "ok");
                True((bool)root["update_available"], "update_available");
                Equal("1.2.3", (string)root["latest_version"], "latest_version");
                Dictionary<string, object> installer =
                    root["installer"] as Dictionary<string, object>;
                True(installer != null, "installer");
                Equal("AndroidTestHelper-Setup-1.2.3.exe", (string)installer["name"], "installer.name");
                string error = UpdateReport.ErrorJson("сбой");
                True(error.Contains("\"ok\":false"), "ошибочный отчёт");
            });

            Run("install.json", delegate
            {
                string root = Path.Combine(
                    TestDirectory(), "ath-state-" + Guid.NewGuid().ToString("N"));
                Directory.CreateDirectory(root);
                try
                {
                    InstallState state = new InstallState();
                    state.Version = "1.2.3";
                    state.InstalledAt = "2026-01-01T00:00:00.0000000Z";
                    state.Files.Add("app.py");
                    state.Files.Add("runtime/pythonw.exe");
                    File.WriteAllText(
                        Path.Combine(root, UpdateConstants.InstallStateFileName),
                        state.ToJson(), new UTF8Encoding(false));
                    InstallState read = InstallState.TryRead(root);
                    True(read != null, "состояние прочитано");
                    Equal("1.2.3", read.Version, "версия состояния");
                    Equal("2", read.Files.Count.ToString(CultureInfo.InvariantCulture), "файлов");
                }
                finally
                {
                    try { Directory.Delete(root, true); } catch { }
                }
            });

            Run("Источник обновлений", delegate
            {
                Throws(delegate { new GitHubReleaseClient(new Uri("http://example.com/latest")); }, "HTTPS");
                GitHubReleaseClient local = new GitHubReleaseClient(
                    new Uri("http://127.0.0.1:12345/latest"));
                True(local != null, "loopback разрешён");
            });

            Run("Параметры установщика", delegate
            {
                InstallerOptions options = InstallerOptions.Parse(new[]
                {
                    "/silent", "/dir=C:\\Apps\\ATH", "/nodesktop", "/nolaunch",
                    "/wait-pid=10,20", "/version=1.2.3"
                });
                True(options.Silent, "silent");
                True(options.UpdateMode == false, "режим установки");
                True(options.DesktopSpecified && !options.DesktopShortcut, "рабочий стол");
                True(options.LaunchSpecified && !options.Launch, "запуск");
                Equal("C:\\Apps\\ATH", options.InstallDirectory, "папка");
                Equal("2", options.WaitPids.Count.ToString(CultureInfo.InvariantCulture), "PID");
                Equal("1.2.3", options.ExpectedVersion, "версия");
                Throws(delegate { InstallerOptions.Parse(new[] { "/unknown" }); }, "Неизвестный");
            });

            Run("Транзакция файлов установщика", delegate
            {
                string root = Path.Combine(
                    TestDirectory(), "tx-" + Guid.NewGuid().ToString("N"));
                string install = Path.Combine(root, "install");
                string backup = Path.Combine(root, "backup");
                string source = Path.Combine(root, "source");
                Directory.CreateDirectory(install);
                Directory.CreateDirectory(source);
                try
                {
                    File.WriteAllText(Path.Combine(install, "app.py"), "old");
                    File.WriteAllText(Path.Combine(install, "old.txt"), "keep");
                    File.WriteAllText(Path.Combine(source, "app.py"), "new");
                    File.WriteAllText(Path.Combine(source, "new.txt"), "added");

                    InstallFileTransaction transaction =
                        new InstallFileTransaction(install, backup);
                    transaction.ApplyFile(Path.Combine(source, "app.py"), "app.py");
                    transaction.ApplyFile(Path.Combine(source, "new.txt"), "new.txt");
                    transaction.DeleteFile("old.txt");
                    Equal("new", File.ReadAllText(Path.Combine(install, "app.py")), "замена");
                    True(File.Exists(Path.Combine(install, "new.txt")), "новый файл");
                    True(!File.Exists(Path.Combine(install, "old.txt")), "удалённый файл");

                    List<string> errors = transaction.Rollback();
                    Equal("0", errors.Count.ToString(CultureInfo.InvariantCulture), "ошибок отката");
                    Equal("old", File.ReadAllText(Path.Combine(install, "app.py")), "возврат");
                    True(!File.Exists(Path.Combine(install, "new.txt")), "новый удалён");
                    True(File.Exists(Path.Combine(install, "old.txt")), "старый возвращён");
                }
                finally
                {
                    try { Directory.Delete(root, true); } catch { }
                }
            });

            Console.WriteLine();
            Console.WriteLine("Пройдено: " + _passed.ToString(CultureInfo.InvariantCulture)
                + ", ошибок: " + _failed.ToString(CultureInfo.InvariantCulture));
            return _failed == 0 ? 0 : 1;
        }

        private sealed class Fixture
        {
            public string PublicKey;
            public string InstallerSha256;
            public ReleaseInfo Release;
            public Dictionary<string, byte[]> Files;
            public FakeReleaseClient Client;
        }

        private static Fixture CreateFixture(
            string version,
            string releaseTag,
            string currentVersion)
        {
            byte[] installer = Encoding.UTF8.GetBytes("installer-binary-placeholder");
            string sha = SignatureVerifier.ComputeSha256(installer);
            string installerName = "AndroidTestHelper-Setup-" + version + ".exe";
            string publicKey;
            byte[] signature;
            byte[] manifest = SignedManifest(
                version, "v" + version, installerName, sha, installer.Length,
                "Описание", out publicKey, out signature);
            byte[] signatureText = Encoding.ASCII.GetBytes(Convert.ToBase64String(signature));

            ReleaseInfo release = new ReleaseInfo();
            release.TagName = releaseTag;
            release.Name = "Release " + version;
            release.PublishedAt = "2026-01-01T00:00:00Z";
            release.Assets.Add(MakeAsset(UpdateConstants.ManifestAssetName, manifest.Length));
            release.Assets.Add(MakeAsset(UpdateConstants.SignatureAssetName, signatureText.Length));
            release.Assets.Add(MakeAsset(installerName, installer.Length));

            Dictionary<string, byte[]> files = new Dictionary<string, byte[]>();
            files[UpdateConstants.ManifestAssetName] = manifest;
            files[UpdateConstants.SignatureAssetName] = signatureText;
            files[installerName] = installer;

            Fixture fixture = new Fixture();
            fixture.PublicKey = publicKey;
            fixture.InstallerSha256 = sha;
            fixture.Release = release;
            fixture.Files = files;
            fixture.Client = new FakeReleaseClient(release, files);
            return fixture;
        }

        private static ReleaseAsset MakeAsset(string name, long size)
        {
            ReleaseAsset asset = new ReleaseAsset();
            asset.Name = name;
            asset.Size = size;
            asset.DownloadUrl = "https://github.com/" + UpdateConstants.Repository
                + "/releases/download/v1.2.3/" + name;
            return asset;
        }

        private static byte[] SignedManifest(
            string version,
            string tag,
            string installerName,
            string sha256,
            long size,
            string notes,
            out string publicKey,
            out byte[] signature)
        {
            Dictionary<string, object> installer = new Dictionary<string, object>();
            installer["name"] = installerName;
            installer["sha256"] = sha256;
            installer["size"] = size;
            Dictionary<string, object> root = new Dictionary<string, object>();
            root["schema"] = 1;
            root["product"] = UpdateConstants.Product;
            root["version"] = version;
            root["tag"] = tag;
            root["published_at"] = "2026-01-01T00:00:00Z";
            root["notes"] = notes;
            root["installer"] = installer;
            JavaScriptSerializer serializer = new JavaScriptSerializer();
            byte[] data = new UTF8Encoding(false).GetBytes(serializer.Serialize(root));
            SignData(data, out publicKey, out signature);
            return data;
        }

        private static void SignData(byte[] data, out string publicKey, out byte[] signature)
        {
            using (RSACng rsa = new RSACng(2048))
            {
                RSAParameters parameters = rsa.ExportParameters(true);
                publicKey = PublicKeyXml(parameters);
                signature = rsa.SignData(
                    data, HashAlgorithmName.SHA256, RSASignaturePadding.Pss);
            }
        }

        private static string PublicKeyXml(RSAParameters parameters)
        {
            StringBuilder builder = new StringBuilder();
            builder.AppendLine("<RSAKeyValue>");
            builder.AppendLine("  <Modulus>" + Convert.ToBase64String(parameters.Modulus) + "</Modulus>");
            builder.AppendLine("  <Exponent>" + Convert.ToBase64String(parameters.Exponent) + "</Exponent>");
            builder.AppendLine("</RSAKeyValue>");
            return builder.ToString();
        }

        private static void Run(string name, Action test)
        {
            try
            {
                test();
                _passed++;
                Console.WriteLine("[OK] " + name);
            }
            catch (Exception exception)
            {
                _failed++;
                Console.WriteLine("[FAIL] " + name + ": " + exception.Message);
            }
        }

        private static string TestDirectory()
        {
            string directory = Path.Combine(
                AppDomain.CurrentDomain.BaseDirectory, "test-temp");
            Directory.CreateDirectory(directory);
            return directory;
        }

        private static void True(bool condition, string message)
        {
            if (!condition)
            {
                throw new Exception("Не выполнено условие: " + message);
            }
        }

        private static void Equal(string expected, string actual, string message)
        {
            if (!string.Equals(expected, actual, StringComparison.Ordinal))
            {
                throw new Exception(
                    message + ": ожидалось «" + expected + "», получено «" + actual + "».");
            }
        }

        private static void Throws(Action action, string expectedText)
        {
            try
            {
                action();
            }
            catch (Exception exception)
            {
                if (exception.Message.IndexOf(expectedText, StringComparison.OrdinalIgnoreCase) < 0)
                {
                    throw new Exception(
                        "Ожидалась ошибка со словом «" + expectedText + "», получено: " + exception.Message);
                }
                return;
            }
            throw new Exception("Ожидалось исключение с текстом «" + expectedText + "».");
        }
    }
}
