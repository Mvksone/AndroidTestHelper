using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Text;
using System.Web.Script.Serialization;

namespace AndroidTestHelper.Update
{
    internal interface IReleaseClient
    {
        ReleaseInfo GetLatestRelease();
        byte[] DownloadBytes(ReleaseAsset asset, long maxBytes);
        void DownloadFile(ReleaseAsset asset, string destination, long maxBytes, Action<long, long> progress);
    }

    /// <summary>
    /// Клиент GitHub Releases API. Поддерживает только HTTPS GitHub; для локальных
    /// интеграционных тестов допускается loopback-адрес.
    /// </summary>
    internal sealed class GitHubReleaseClient : IReleaseClient
    {
        private readonly Uri _latestReleaseUri;
        private readonly bool _loopback;

        static GitHubReleaseClient()
        {
            try
            {
                ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            }
            catch
            {
                // На очень старых системах настройка может быть недоступна.
            }
        }

        public GitHubReleaseClient()
            : this(new Uri(UpdateConstants.LatestReleaseUrl))
        {
        }

        public GitHubReleaseClient(Uri latestReleaseUri)
        {
            if (latestReleaseUri == null)
            {
                throw new ArgumentNullException("latestReleaseUri");
            }
            if (latestReleaseUri.IsLoopback)
            {
                if (!string.Equals(latestReleaseUri.Scheme, Uri.UriSchemeHttp, StringComparison.OrdinalIgnoreCase)
                    && !string.Equals(latestReleaseUri.Scheme, Uri.UriSchemeHttps, StringComparison.OrdinalIgnoreCase))
                {
                    throw new UpdateException("Локальный источник обновлений должен использовать HTTP или HTTPS.");
                }
                _loopback = true;
            }
            else
            {
                if (!string.Equals(latestReleaseUri.Scheme, Uri.UriSchemeHttps, StringComparison.OrdinalIgnoreCase)
                    || !string.Equals(latestReleaseUri.Host, "api.github.com", StringComparison.OrdinalIgnoreCase))
                {
                    throw new UpdateException(
                        "Источник обновлений должен быть GitHub API по HTTPS.");
                }
            }
            _latestReleaseUri = latestReleaseUri;
        }

        public ReleaseInfo GetLatestRelease()
        {
            using (HttpWebResponse response = Send(_latestReleaseUri, "application/vnd.github+json"))
            {
                byte[] payload = ReadLimited(response, UpdateConstants.MaxReleaseJsonBytes);
                string text;
                try
                {
                    text = new UTF8Encoding(false, true).GetString(payload);
                }
                catch (DecoderFallbackException exception)
                {
                    throw new UpdateException("GitHub вернул повреждённый ответ.", exception);
                }
                return ParseRelease(text);
            }
        }

        public byte[] DownloadBytes(ReleaseAsset asset, long maxBytes)
        {
            RejectNull(asset);
            Uri uri = ParseAssetUri(asset.DownloadUrl);
            using (HttpWebResponse response = SendAsset(uri))
            {
                return ReadLimited(response, maxBytes);
            }
        }

        public void DownloadFile(
            ReleaseAsset asset,
            string destination,
            long maxBytes,
            Action<long, long> progress)
        {
            RejectNull(asset);
            if (string.IsNullOrWhiteSpace(destination))
            {
                throw new ArgumentException("Не задан путь для загрузки.", "destination");
            }
            Uri uri = ParseAssetUri(asset.DownloadUrl);
            using (HttpWebResponse response = SendAsset(uri))
            {
                long contentLength = response.ContentLength;
                if (contentLength > maxBytes)
                {
                    throw new UpdateException("Файл обновления слишком большой.");
                }
                if (maxBytes > 0 && contentLength < 0)
                {
                    contentLength = maxBytes;
                }

                long total = 0;
                try
                {
                    using (Stream source = response.GetResponseStream())
                    using (FileStream target = new FileStream(
                        destination, FileMode.Create, FileAccess.Write, FileShare.None, 128 * 1024))
                    {
                        byte[] buffer = new byte[128 * 1024];
                        int read;
                        while ((read = source.Read(buffer, 0, buffer.Length)) > 0)
                        {
                            total += read;
                            if (total > maxBytes)
                            {
                                throw new UpdateException("Файл обновления слишком большой.");
                            }
                            target.Write(buffer, 0, read);
                            if (progress != null)
                            {
                                progress(total, contentLength);
                            }
                        }
                        target.Flush(true);
                    }
                }
                catch (UpdateException)
                {
                    TryDelete(destination);
                    throw;
                }
                catch (Exception exception)
                {
                    TryDelete(destination);
                    throw new UpdateException(
                        "Не удалось скачать обновление: " + exception.Message, exception);
                }
            }
        }

        private HttpWebResponse SendAsset(Uri uri)
        {
            return Send(uri, "*/*");
        }

        private HttpWebResponse Send(Uri uri, string accept)
        {
            Uri current = uri;
            for (int redirect = 0; redirect <= UpdateConstants.MaxRedirects; redirect++)
            {
                ValidateNetworkUri(current, _latestReleaseUri, _loopback);
                HttpWebRequest request = (HttpWebRequest)WebRequest.Create(current);
                request.Method = "GET";
                request.UserAgent = UpdateConstants.UserAgent;
                request.Accept = accept;
                request.AllowAutoRedirect = false;
                request.Timeout = UpdateConstants.RequestTimeoutMs;
                request.ReadWriteTimeout = UpdateConstants.ReadWriteTimeoutMs;
                request.AutomaticDecompression = DecompressionMethods.None;
                request.ServicePoint.Expect100Continue = false;
                if (string.Equals(current.Host, "api.github.com", StringComparison.OrdinalIgnoreCase))
                {
                    request.Headers["X-GitHub-Api-Version"] = "2022-11-28";
                }

                HttpWebResponse response;
                try
                {
                    response = request.GetResponse() as HttpWebResponse;
                }
                catch (WebException exception)
                {
                    throw MapWebException(exception, current);
                }
                if (response == null)
                {
                    throw new UpdateException("GitHub не вернул ответ.");
                }

                int status = (int)response.StatusCode;
                if (status == 301 || status == 302 || status == 303 || status == 307 || status == 308)
                {
                    string location = response.Headers["Location"];
                    response.Close();
                    if (string.IsNullOrWhiteSpace(location))
                    {
                        throw new UpdateException("GitHub вернул перенаправление без адреса.");
                    }
                    Uri next;
                    if (!Uri.TryCreate(current, location, out next))
                    {
                        throw new UpdateException("GitHub вернул некорректное перенаправление.");
                    }
                    current = next;
                    continue;
                }
                if (status >= 400)
                {
                    response.Close();
                    string message = status == 403
                        ? "GitHub ограничил частоту запросов. Повторите обновление позже."
                        : "GitHub вернул ошибку " + status.ToString(CultureInfo.InvariantCulture) + ".";
                    throw new UpdateException(message);
                }
                return response;
            }
            throw new UpdateException("GitHub вернул слишком много перенаправлений.");
        }

        private static void ValidateNetworkUri(Uri uri, Uri latestReleaseUri, bool loopback)
        {
            if (uri == null)
            {
                throw new UpdateException("Не задан адрес обновления.");
            }
            if (loopback)
            {
                if (!uri.IsLoopback
                    || (!string.Equals(uri.Scheme, Uri.UriSchemeHttp, StringComparison.OrdinalIgnoreCase)
                        && !string.Equals(uri.Scheme, Uri.UriSchemeHttps, StringComparison.OrdinalIgnoreCase)))
                {
                    throw new UpdateException("Источник обновления попытался обратиться не на локальный адрес.");
                }
                return;
            }

            if (!string.Equals(uri.Scheme, Uri.UriSchemeHttps, StringComparison.OrdinalIgnoreCase))
            {
                throw new UpdateException("Обновление должно загружаться по HTTPS.");
            }
            string host = uri.Host;
            bool api = string.Equals(host, "api.github.com", StringComparison.OrdinalIgnoreCase);
            bool github = string.Equals(host, "github.com", StringComparison.OrdinalIgnoreCase);
            bool assets = host.EndsWith(".githubusercontent.com", StringComparison.OrdinalIgnoreCase);
            if (!api && !github && !assets)
            {
                throw new UpdateException("GitHub перенаправил обновление на посторонний адрес.");
            }
            if (api && uri.AbsolutePath.StartsWith("/repos/", StringComparison.OrdinalIgnoreCase)
                && !uri.AbsolutePath.StartsWith(
                    "/repos/" + UpdateConstants.Repository + "/",
                    StringComparison.OrdinalIgnoreCase))
            {
                throw new UpdateException("Адрес GitHub API относится к другому репозиторию.");
            }
        }

        private static UpdateException MapWebException(WebException exception, Uri uri)
        {
            HttpWebResponse response = exception.Response as HttpWebResponse;
            if (response != null)
            {
                int status = (int)response.StatusCode;
                response.Close();
                if (status == 403)
                {
                    return new UpdateException(
                        "GitHub ограничил частоту запросов. Повторите обновление позже.", exception);
                }
                if (status == 404)
                {
                    return new UpdateException(
                        "На GitHub не найден опубликованный релиз или файл обновления (HTTP 404).",
                        exception);
                }
                if (status >= 500)
                {
                    return new UpdateException(
                        "GitHub временно недоступен (HTTP " + status.ToString(CultureInfo.InvariantCulture) + "). "
                        + "Повторите обновление позже.", exception);
                }
                return new UpdateException(
                    "Не удалось получить обновление с GitHub (HTTP "
                    + status.ToString(CultureInfo.InvariantCulture) + ").", exception);
            }
            if (exception.Status == WebExceptionStatus.Timeout)
            {
                return new UpdateException("GitHub не ответил вовремя. Проверьте подключение к сети.", exception);
            }
            return new UpdateException(
                "Не удалось подключиться к GitHub: " + exception.Message, exception);
        }

        private ReleaseInfo ParseRelease(string text)
        {
            Dictionary<string, object> root;
            try
            {
                JavaScriptSerializer serializer = new JavaScriptSerializer();
                serializer.MaxJsonLength = (int)UpdateConstants.MaxReleaseJsonBytes;
                root = serializer.DeserializeObject(text) as Dictionary<string, object>;
            }
            catch (Exception exception)
            {
                throw new UpdateException("GitHub вернул повреждённый ответ.", exception);
            }
            if (root == null)
            {
                throw new UpdateException("GitHub вернул неожиданный ответ.");
            }

            ReleaseInfo release = new ReleaseInfo();
            release.TagName = UpdateManifest.RequireString(root, "tag_name");
            release.Name = UpdateManifest.OptionalString(root, "name");
            release.Body = UpdateManifest.OptionalString(root, "body");
            release.PublishedAt = UpdateManifest.OptionalString(root, "published_at");
            release.Draft = ReadBool(root, "draft");
            release.Prerelease = ReadBool(root, "prerelease");
            if (release.Draft || release.Prerelease)
            {
                throw new UpdateException(
                    "Последний релиз GitHub является черновиком или предварительной версией.");
            }

            object assetsValue;
            if (!root.TryGetValue("assets", out assetsValue))
            {
                throw new UpdateException("В ответе GitHub нет списка файлов релиза.");
            }
            object[] assets = assetsValue as object[];
            if (assets == null)
            {
                throw new UpdateException("GitHub вернул неверный список файлов релиза.");
            }
            foreach (object item in assets)
            {
                Dictionary<string, object> source = item as Dictionary<string, object>;
                if (source == null)
                {
                    throw new UpdateException("GitHub вернул неверное описание файла релиза.");
                }
                ReleaseAsset asset = new ReleaseAsset();
                asset.Name = UpdateManifest.RequireString(source, "name");
                asset.Size = UpdateManifest.RequireLong(source, "size");
                asset.DownloadUrl = UpdateManifest.RequireString(source, "browser_download_url");
                ParseAssetUri(asset.DownloadUrl);
                release.Assets.Add(asset);
            }
            return release;
        }

        private Uri ParseAssetUri(string value)
        {
            Uri uri;
            if (!Uri.TryCreate(value, UriKind.Absolute, out uri))
            {
                throw new UpdateException("В описании релиза указан некорректный адрес файла.");
            }
            ValidateNetworkUri(uri, _latestReleaseUri, _loopback);
            return uri;
        }

        private static bool ReadBool(Dictionary<string, object> source, string key)
        {
            object value;
            if (!source.TryGetValue(key, out value) || value == null)
            {
                return false;
            }
            if (value is bool)
            {
                return (bool)value;
            }
            return Convert.ToBoolean(value, CultureInfo.InvariantCulture);
        }

        private static byte[] ReadLimited(HttpWebResponse response, long maxBytes)
        {
            if (response == null)
            {
                throw new UpdateException("GitHub не вернул ответ.");
            }
            long length = response.ContentLength;
            if (length > maxBytes)
            {
                throw new UpdateException("Ответ GitHub слишком большой.");
            }
            using (Stream stream = response.GetResponseStream())
            using (MemoryStream memory = new MemoryStream())
            {
                if (stream == null)
                {
                    throw new UpdateException("GitHub вернул пустой ответ.");
                }
                byte[] buffer = new byte[64 * 1024];
                long total = 0;
                int read;
                try
                {
                    while ((read = stream.Read(buffer, 0, buffer.Length)) > 0)
                    {
                        total += read;
                        if (total > maxBytes)
                        {
                            throw new UpdateException("Ответ GitHub слишком большой.");
                        }
                        memory.Write(buffer, 0, read);
                    }
                }
                catch (UpdateException)
                {
                    throw;
                }
                catch (Exception exception)
                {
                    throw new UpdateException(
                        "Не удалось дочитать ответ GitHub: " + exception.Message, exception);
                }
                return memory.ToArray();
            }
        }

        private static void RejectNull(ReleaseAsset asset)
        {
            if (asset == null || string.IsNullOrWhiteSpace(asset.DownloadUrl))
            {
                throw new UpdateException("В релизе не указан адрес файла обновления.");
            }
        }

        private static void TryDelete(string path)
        {
            try
            {
                if (File.Exists(path))
                {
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
