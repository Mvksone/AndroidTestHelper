using System;
using System.Collections.Generic;

namespace AndroidTestHelper.Update
{
    internal sealed class ReleaseAsset
    {
        public string Name;
        public long Size;
        public string DownloadUrl;
    }

    internal sealed class ReleaseInfo
    {
        public string TagName;
        public string Name;
        public string Body;
        public string PublishedAt;
        public bool Draft;
        public bool Prerelease;
        public List<ReleaseAsset> Assets = new List<ReleaseAsset>();

        public ReleaseAsset FindUniqueAsset(string name)
        {
            ReleaseAsset found = null;
            foreach (ReleaseAsset asset in Assets)
            {
                if (!string.Equals(asset.Name, name, StringComparison.Ordinal))
                {
                    continue;
                }
                if (found != null)
                {
                    throw new UpdateException("В релизе GitHub несколько файлов с именем " + name + ".");
                }
                found = asset;
            }
            if (found == null)
            {
                throw new UpdateException("В релизе GitHub нет файла " + name + ".");
            }
            return found;
        }
    }
}
