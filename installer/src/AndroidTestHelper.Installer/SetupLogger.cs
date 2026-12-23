using System;
using System.IO;
using System.Text;

namespace AndroidTestHelper.Installer
{
    internal sealed class SetupLogger
    {
        private readonly object _sync = new object();
        private readonly string _path;
        private readonly UTF8Encoding _encoding = new UTF8Encoding(false);

        public SetupLogger(string path)
        {
            _path = path ?? "";
        }

        public string Path
        {
            get { return _path; }
        }

        public void Start(string message)
        {
            try
            {
                if (string.IsNullOrWhiteSpace(_path))
                {
                    return;
                }
                string directory = System.IO.Path.GetDirectoryName(System.IO.Path.GetFullPath(_path));
                if (!string.IsNullOrEmpty(directory))
                {
                    Directory.CreateDirectory(directory);
                }
                lock (_sync)
                {
                    File.AppendAllText(
                        _path,
                        Environment.NewLine + "=== " + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss")
                        + " " + message + " ===" + Environment.NewLine,
                        _encoding);
                }
            }
            catch
            {
                // Журнал не должен мешать установке.
            }
        }

        public void Info(string message)
        {
            Write("INFO", message);
        }

        public void Warn(string message)
        {
            Write("WARN", message);
        }

        public void Error(string message)
        {
            Write("ERROR", message);
        }

        private void Write(string level, string message)
        {
            try
            {
                if (string.IsNullOrWhiteSpace(_path))
                {
                    return;
                }
                lock (_sync)
                {
                    File.AppendAllText(
                        _path,
                        DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff") + " [" + level + "] "
                        + (message ?? "") + Environment.NewLine,
                        _encoding);
                }
            }
            catch
            {
                // Журнал не должен мешать установке.
            }
        }
    }
}
