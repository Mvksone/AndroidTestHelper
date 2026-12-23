using System;
using System.Diagnostics;
using System.IO;

namespace AndroidTestHelper.Update
{
    internal static class ProductLauncher
    {
        public static void Launch(string installDirectory)
        {
            string root = Path.GetFullPath(installDirectory);
            string python = Path.Combine(Path.Combine(root, "runtime"), "pythonw.exe");
            string app = Path.Combine(root, "app.py");
            if (!File.Exists(python) || !File.Exists(app))
            {
                throw new UpdateException("Не найдены файлы запуска приложения.");
            }
            ProcessStartInfo start = new ProcessStartInfo();
            start.FileName = python;
            start.Arguments = "-E -s -B \"" + app + "\"";
            start.WorkingDirectory = root;
            start.UseShellExecute = true;
            Process.Start(start);
        }
    }
}
