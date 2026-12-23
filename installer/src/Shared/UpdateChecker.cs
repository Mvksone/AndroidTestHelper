using System;

namespace AndroidTestHelper.Update
{
    internal sealed class UpdateCheckResult
    {
        public bool UpdateAvailable;
        public string CurrentVersion;
        public string LatestVersion;
        public string Tag;
        public string Notes;
        public string PublishedAt;
        public string InstallerName;
        public string InstallerSha256;
        public long InstallerSize;
        public ReleaseAsset InstallerAsset;
    }

    /// <summary>Проверка релиза GitHub по подписанному манифесту.</summary>
    internal sealed class UpdateChecker
    {
        private readonly IReleaseClient _client;
        private readonly string _publicKeyXml;
        private readonly string _currentVersion;

        public UpdateChecker(string currentVersion, string publicKeyXml, IReleaseClient client)
        {
            if (client == null)
            {
                throw new ArgumentNullException("client");
            }
            SemVersion parsedCurrent;
            if (!SemVersion.TryParse(currentVersion, out parsedCurrent))
            {
                throw new UpdateException("Не удалось определить текущую версию приложения.");
            }
            _currentVersion = parsedCurrent.ToString();
            _publicKeyXml = publicKeyXml;
            _client = client;
        }

        public UpdateCheckResult Check()
        {
            ReleaseInfo release = _client.GetLatestRelease();
            SemVersion releaseVersion;
            if (!SemVersion.TryParse(release.TagName, out releaseVersion))
            {
                throw new UpdateException(
                    "Последний релиз GitHub имеет недопустимый тег версии: " + release.TagName);
            }

            ReleaseAsset manifestAsset = release.FindUniqueAsset(UpdateConstants.ManifestAssetName);
            ReleaseAsset signatureAsset = release.FindUniqueAsset(UpdateConstants.SignatureAssetName);
            if (manifestAsset.Size <= 0 || manifestAsset.Size > UpdateConstants.MaxManifestBytes)
            {
                throw new UpdateException("Манифест обновления имеет недопустимый размер.");
            }
            if (signatureAsset.Size <= 0 || signatureAsset.Size > UpdateConstants.MaxSignatureBytes)
            {
                throw new UpdateException("Файл подписи обновления имеет недопустимый размер.");
            }

            byte[] manifestBytes = _client.DownloadBytes(
                manifestAsset, UpdateConstants.MaxManifestBytes);
            byte[] signatureAssetBytes = _client.DownloadBytes(
                signatureAsset, UpdateConstants.MaxSignatureBytes);
            byte[] signature = SignatureVerifier.DecodeSignatureText(signatureAssetBytes);
            SignatureVerifier.VerifyPssSha256(manifestBytes, signature, _publicKeyXml);

            UpdateManifest manifest = UpdateManifest.Parse(manifestBytes);
            if (!manifest.ParsedVersion.Equals(releaseVersion))
            {
                throw new UpdateException(
                    "Версия в подписанном манифесте не совпадает с тегом релиза GitHub.");
            }

            ReleaseAsset installer = release.FindUniqueAsset(manifest.InstallerName);
            if (installer.Size > 0 && installer.Size != manifest.InstallerSize)
            {
                throw new UpdateException(
                    "Размер установщика в релизе не совпадает с подписанным манифестом.");
            }

            SemVersion current = SemVersion.Parse(_currentVersion);
            UpdateCheckResult result = new UpdateCheckResult();
            result.CurrentVersion = current.ToString();
            result.LatestVersion = manifest.ParsedVersion.ToString();
            result.Tag = manifest.Tag;
            result.Notes = manifest.Notes;
            result.PublishedAt = manifest.PublishedAt;
            result.InstallerName = manifest.InstallerName;
            result.InstallerSha256 = manifest.InstallerSha256;
            result.InstallerSize = manifest.InstallerSize;
            result.InstallerAsset = installer;
            result.UpdateAvailable = manifest.ParsedVersion.CompareTo(current) > 0;
            return result;
        }
    }
}
