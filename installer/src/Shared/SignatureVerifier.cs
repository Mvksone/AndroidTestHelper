using System;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Xml;

namespace AndroidTestHelper.Update
{
    /// <summary>Проверка отсоединённой подписи RSA-PSS (SHA-256, salt = 32).</summary>
    internal static class SignatureVerifier
    {
        public static byte[] DecodeSignatureText(byte[] signatureAsset)
        {
            if (signatureAsset == null || signatureAsset.Length == 0)
            {
                throw new UpdateException("Файл подписи обновления пуст.");
            }
            if (signatureAsset.Length > UpdateConstants.MaxSignatureBytes)
            {
                throw new UpdateException("Файл подписи обновления слишком большой.");
            }
            string text;
            try
            {
                text = Encoding.ASCII.GetString(signatureAsset).Trim();
            }
            catch (Exception exception)
            {
                throw new UpdateException("Не удалось прочитать подпись обновления.", exception);
            }
            if (text.Length == 0)
            {
                throw new UpdateException("Файл подписи обновления пуст.");
            }
            try
            {
                return Convert.FromBase64String(text);
            }
            catch (FormatException exception)
            {
                throw new UpdateException("Файл подписи обновления повреждён.", exception);
            }
        }

        public static void VerifyPssSha256(byte[] data, byte[] signature, string publicKeyXml)
        {
            if (data == null || data.Length == 0)
            {
                throw new UpdateException("Нет данных для проверки подписи.");
            }
            if (signature == null || signature.Length == 0)
            {
                throw new UpdateException("Подпись обновления пуста.");
            }
            RSAParameters parameters = ParsePublicKey(publicKeyXml);
            if (parameters.Modulus == null || parameters.Modulus.Length < 256)
            {
                throw new UpdateException("Открытый ключ обновления слишком короткий.");
            }
            if (signature.Length != parameters.Modulus.Length)
            {
                throw new UpdateException("Подпись обновления имеет неверную длину.");
            }

            try
            {
                using (RSACng rsa = new RSACng())
                {
                    rsa.ImportParameters(parameters);
                    bool valid = rsa.VerifyData(
                        data,
                        signature,
                        HashAlgorithmName.SHA256,
                        RSASignaturePadding.Pss);
                    if (!valid)
                    {
                        throw new UpdateException(
                            "Подпись обновления недействительна. Обновление отклонено.");
                    }
                }
            }
            catch (UpdateException)
            {
                throw;
            }
            catch (CryptographicException exception)
            {
                throw new UpdateException(
                    "Не удалось проверить подпись обновления: " + exception.Message, exception);
            }
        }

        public static RSAParameters ParsePublicKey(string publicKeyXml)
        {
            if (string.IsNullOrWhiteSpace(publicKeyXml))
            {
                throw new UpdateException("Открытый ключ обновления не задан.");
            }
            try
            {
                XmlDocument document = new XmlDocument();
                document.XmlResolver = null;
                XmlReaderSettings settings = new XmlReaderSettings();
                settings.DtdProcessing = DtdProcessing.Prohibit;
                settings.XmlResolver = null;
                using (StringReader text = new StringReader(publicKeyXml))
                using (XmlReader reader = XmlReader.Create(text, settings))
                {
                    document.Load(reader);
                }
                XmlElement root = document.DocumentElement;
                if (root == null || root.Name != "RSAKeyValue")
                {
                    throw new UpdateException("Открытый ключ обновления имеет неверный формат.");
                }
                RSAParameters parameters = new RSAParameters();
                parameters.Modulus = ReadElement(root, "Modulus");
                parameters.Exponent = ReadElement(root, "Exponent");
                return parameters;
            }
            catch (UpdateException)
            {
                throw;
            }
            catch (Exception exception)
            {
                throw new UpdateException("Не удалось разобрать открытый ключ обновления.", exception);
            }
        }

        private static byte[] ReadElement(XmlElement root, string name)
        {
            XmlNode node = root.SelectSingleNode(name);
            if (node == null || string.IsNullOrWhiteSpace(node.InnerText))
            {
                throw new UpdateException("В открытом ключе обновления нет поля " + name + ".");
            }
            try
            {
                return Convert.FromBase64String(node.InnerText.Trim());
            }
            catch (FormatException exception)
            {
                throw new UpdateException("Поле " + name + " открытого ключа повреждено.", exception);
            }
        }

        public static string ComputeSha256(string path)
        {
            using (SHA256 sha = SHA256.Create())
            using (FileStream stream = new FileStream(
                path, FileMode.Open, FileAccess.Read, FileShare.Read, 128 * 1024))
            {
                byte[] hash = sha.ComputeHash(stream);
                return ToHex(hash);
            }
        }

        public static string ComputeSha256(byte[] data)
        {
            using (SHA256 sha = SHA256.Create())
            {
                return ToHex(sha.ComputeHash(data ?? new byte[0]));
            }
        }

        public static string ToHex(byte[] bytes)
        {
            StringBuilder builder = new StringBuilder(bytes.Length * 2);
            foreach (byte value in bytes)
            {
                builder.Append(value.ToString("x2", System.Globalization.CultureInfo.InvariantCulture));
            }
            return builder.ToString();
        }
    }
}
