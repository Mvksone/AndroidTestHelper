using System;
using System.IO;

namespace AndroidTestHelper.Update
{
    internal static class PathSafety
    {
        /// <summary>
        /// Объединяет корень и относительный путь, не позволяя выйти за пределы корня
        /// и создать альтернативный поток NTFS через двоеточие.
        /// </summary>
        public static string CombineInside(string root, string relative)
        {
            if (string.IsNullOrEmpty(root))
            {
                throw new ArgumentException("Не задана папка установки.", "root");
            }
            if (string.IsNullOrWhiteSpace(relative))
            {
                throw new UpdateException("В списке файлов есть пустой путь.");
            }

            string normalized = relative.Replace('\\', '/').Trim();
            if (normalized.Length == 0 || normalized.StartsWith("/", StringComparison.Ordinal))
            {
                throw new UpdateException("Недопустимый путь в архиве: " + relative);
            }

            string[] parts = normalized.Split(new[] { '/' }, StringSplitOptions.RemoveEmptyEntries);
            foreach (string part in parts)
            {
                if (part == "." || part == ".." || part.IndexOf(':') >= 0
                    || part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0)
                {
                    throw new UpdateException("Недопустимый путь в архиве: " + relative);
                }
            }

            string rootFull = Path.GetFullPath(root);
            if (!rootFull.EndsWith(Path.DirectorySeparatorChar.ToString(), StringComparison.Ordinal))
            {
                rootFull += Path.DirectorySeparatorChar;
            }
            string combined = Path.GetFullPath(Path.Combine(rootFull, string.Join(
                Path.DirectorySeparatorChar.ToString(), parts)));
            if (!combined.StartsWith(rootFull, StringComparison.OrdinalIgnoreCase))
            {
                throw new UpdateException("Путь выходит за пределы папки установки: " + relative);
            }
            return combined;
        }

        public static bool IsInside(string root, string path)
        {
            if (string.IsNullOrEmpty(root) || string.IsNullOrEmpty(path))
            {
                return false;
            }
            string rootFull = Path.GetFullPath(root);
            if (!rootFull.EndsWith(Path.DirectorySeparatorChar.ToString(), StringComparison.Ordinal))
            {
                rootFull += Path.DirectorySeparatorChar;
            }
            string pathFull;
            try
            {
                pathFull = Path.GetFullPath(path);
            }
            catch
            {
                return false;
            }
            return pathFull.StartsWith(rootFull, StringComparison.OrdinalIgnoreCase);
        }
    }
}
