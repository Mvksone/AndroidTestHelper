namespace AndroidTestHelper.Update
{
    internal static class UpdateConstants
    {
        public const string Product = "AndroidTestHelper";
        public const string ProductName = "Android Test Helper";
        public const string Repository = "Mvksone/AndroidTestHelper";

        public const string LatestReleaseUrl =
            "https://api.github.com/repos/" + Repository + "/releases/latest";

        public const string ManifestAssetName = "update.json";
        public const string SignatureAssetName = "update.json.sig";
        public const string InstallStateFileName = "install.json";

        public const string UserAgent = "AndroidTestHelper-Updater/1.0";
        public const int ManifestSchema = 1;

        public const long MaxManifestBytes = 1024L * 1024L;
        public const long MaxSignatureBytes = 16L * 1024L;
        public const long MaxInstallerBytes = 512L * 1024L * 1024L;
        public const long MaxReleaseJsonBytes = 4L * 1024L * 1024L;

        public const int MaxRedirects = 5;
        public const int RequestTimeoutMs = 30000;
        public const int ReadWriteTimeoutMs = 120000;

        public const string UpdaterExeName = "AndroidTestHelper.Updater.exe";
        public const string InstallerExeName = "AndroidTestHelper.Setup.exe";
    }
}
