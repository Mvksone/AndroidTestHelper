using System;
using System.IO;
using System.Reflection;
using System.Text;
using AndroidTestHelper.Update;

namespace AndroidTestHelper.Updater
{
    internal static class EmbeddedPublicKey
    {
        public const string ResourceName =
            "AndroidTestHelper.Updater.update-key.public.xml";

        public static string Load()
        {
            using (Stream stream = Assembly.GetExecutingAssembly()
                .GetManifestResourceStream(ResourceName))
            {
                if (stream == null)
                {
                    throw new UpdateException(
                        "В обновляторе отсутствует встроенный открытый ключ подписи.");
                }
                using (StreamReader reader = new StreamReader(stream, Encoding.UTF8, true))
                {
                    string text = reader.ReadToEnd();
                    if (string.IsNullOrWhiteSpace(text))
                    {
                        throw new UpdateException("Встроенный открытый ключ подписи пуст.");
                    }
                    return text;
                }
            }
        }
    }
}
