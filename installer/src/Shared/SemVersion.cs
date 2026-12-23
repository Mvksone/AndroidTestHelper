using System;
using System.Globalization;
using System.Text.RegularExpressions;

namespace AndroidTestHelper.Update
{
    /// <summary>Стабильная версия вида 1.2.3 (допускается префикс v).</summary>
    internal struct SemVersion : IComparable<SemVersion>, IEquatable<SemVersion>
    {
        private static readonly Regex VersionRegex = new Regex(
            @"^v?(\d{1,9})\.(\d{1,9})\.(\d{1,9})$",
            RegexOptions.Compiled | RegexOptions.CultureInvariant | RegexOptions.IgnoreCase);

        public readonly int Major;
        public readonly int Minor;
        public readonly int Patch;

        public SemVersion(int major, int minor, int patch)
        {
            if (major < 0 || minor < 0 || patch < 0)
            {
                throw new ArgumentOutOfRangeException("Версия не может быть отрицательной.");
            }
            Major = major;
            Minor = minor;
            Patch = patch;
        }

        public static bool TryParse(string text, out SemVersion version)
        {
            version = new SemVersion(0, 0, 0);
            if (string.IsNullOrEmpty(text))
            {
                return false;
            }
            Match match = VersionRegex.Match(text.Trim());
            if (!match.Success)
            {
                return false;
            }
            int major;
            int minor;
            int patch;
            if (!int.TryParse(match.Groups[1].Value, NumberStyles.None, CultureInfo.InvariantCulture, out major)
                || !int.TryParse(match.Groups[2].Value, NumberStyles.None, CultureInfo.InvariantCulture, out minor)
                || !int.TryParse(match.Groups[3].Value, NumberStyles.None, CultureInfo.InvariantCulture, out patch))
            {
                return false;
            }
            version = new SemVersion(major, minor, patch);
            return true;
        }

        public static SemVersion Parse(string text)
        {
            SemVersion version;
            if (!TryParse(text, out version))
            {
                throw new UpdateException("Некорректная версия: " + (text ?? "(пусто)"));
            }
            return version;
        }

        public int CompareTo(SemVersion other)
        {
            int result = Major.CompareTo(other.Major);
            if (result != 0)
            {
                return result;
            }
            result = Minor.CompareTo(other.Minor);
            if (result != 0)
            {
                return result;
            }
            return Patch.CompareTo(other.Patch);
        }

        public bool Equals(SemVersion other)
        {
            return Major == other.Major && Minor == other.Minor && Patch == other.Patch;
        }

        public override bool Equals(object obj)
        {
            return obj is SemVersion && Equals((SemVersion)obj);
        }

        public override int GetHashCode()
        {
            unchecked
            {
                int hash = Major;
                hash = (hash * 397) ^ Minor;
                hash = (hash * 397) ^ Patch;
                return hash;
            }
        }

        public override string ToString()
        {
            return Major.ToString(CultureInfo.InvariantCulture) + "."
                + Minor.ToString(CultureInfo.InvariantCulture) + "."
                + Patch.ToString(CultureInfo.InvariantCulture);
        }
    }
}
