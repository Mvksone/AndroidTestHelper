using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Threading;
using System.Windows.Forms;
using AndroidTestHelper.Update;

namespace AndroidTestHelper.Installer
{
    internal sealed class InstallerForm : Form
    {
        private readonly InstallerOptions _options;
        private readonly SetupLogger _log;
        private readonly string _version;
        private readonly string _installedVersion;
        private readonly string _installedDirectory;

        private TextBox _pathBox;
        private Button _browseButton;
        private CheckBox _launchBox;
        private CheckBox _desktopBox;
        private Button _installButton;
        private Button _cancelButton;
        private ProgressBar _progressBar;
        private Label _statusLabel;
        private bool _busy;
        private bool _finished;
        private bool _allowClose;

        public InstallerForm(InstallerOptions options, SetupLogger log, string version)
        {
            _options = options;
            _log = log;
            _version = version;
            _installedDirectory = InstallRegistry.ReadInstallLocation();
            _installedVersion = InstallRegistry.ReadVersion();

            Text = options.UpdateMode ? "Обновление Android Test Helper" : "Установка Android Test Helper";
            Font = new Font("Segoe UI", 9.5F, FontStyle.Regular, GraphicsUnit.Point);
            BackColor = Color.White;
            ClientSize = new Size(660, 470);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            AutoScaleMode = AutoScaleMode.Dpi;
            AutoScaleDimensions = new SizeF(96F, 96F);
            try
            {
                Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            }
            catch
            {
                // Иконка окна не критична.
            }

            BuildLayout();
            LoadDefaultValues();
        }

        public int ExitCodeValue { get; private set; }

        private void BuildLayout()
        {
            Panel header = new Panel();
            header.Dock = DockStyle.Top;
            header.Height = 104;
            header.BackColor = Color.FromArgb(29, 78, 216);

            Label title = new Label();
            title.AutoSize = true;
            title.Text = _options.UpdateMode
                ? "Обновление Android Test Helper"
                : "Установка Android Test Helper";
            title.ForeColor = Color.White;
            title.Font = new Font("Segoe UI", 18F, FontStyle.Bold, GraphicsUnit.Point);
            title.Location = new Point(24, 20);
            header.Controls.Add(title);

            Label subtitle = new Label();
            subtitle.AutoSize = true;
            subtitle.Text = "Версия " + _version + "  •  встроенный Python  •  ярлыки и удаление";
            subtitle.ForeColor = Color.FromArgb(219, 234, 254);
            subtitle.Font = new Font("Segoe UI", 9.5F, FontStyle.Regular, GraphicsUnit.Point);
            subtitle.Location = new Point(27, 64);
            header.Controls.Add(subtitle);

            Panel footer = new Panel();
            footer.Dock = DockStyle.Bottom;
            footer.Height = 66;
            footer.BackColor = Color.FromArgb(248, 250, 252);
            footer.Paint += delegate(object sender, PaintEventArgs args)
            {
                using (Pen pen = new Pen(Color.FromArgb(226, 232, 240)))
                {
                    args.Graphics.DrawLine(pen, 0, 0, footer.Width, 0);
                }
            };

            _cancelButton = new Button();
            _cancelButton.Text = "Отмена";
            _cancelButton.Size = new Size(100, 32);
            _cancelButton.Anchor = AnchorStyles.Right | AnchorStyles.Top;
            _cancelButton.Location = new Point(footer.Width - 124, 17);
            _cancelButton.Click += delegate { OnCancelClicked(); };
            footer.Controls.Add(_cancelButton);

            _installButton = new Button();
            _installButton.Text = _options.UpdateMode ? "Обновить" : "Установить";
            _installButton.Size = new Size(118, 32);
            _installButton.Anchor = AnchorStyles.Right | AnchorStyles.Top;
            _installButton.Location = new Point(footer.Width - 250, 17);
            _installButton.BackColor = Color.FromArgb(37, 99, 235);
            _installButton.ForeColor = Color.White;
            _installButton.FlatStyle = FlatStyle.Flat;
            _installButton.FlatAppearance.BorderSize = 0;
            _installButton.Font = new Font("Segoe UI", 9.5F, FontStyle.Bold, GraphicsUnit.Point);
            _installButton.Click += delegate { OnInstallClicked(); };
            footer.Controls.Add(_installButton);

            Panel content = new Panel();
            content.Dock = DockStyle.Fill;
            content.BackColor = Color.White;
            Controls.Add(content);

            Label pathLabel = new Label();
            pathLabel.AutoSize = true;
            pathLabel.Text = "Папка установки";
            pathLabel.Font = new Font("Segoe UI", 9.5F, FontStyle.Bold, GraphicsUnit.Point);
            pathLabel.Location = new Point(24, 16);
            content.Controls.Add(pathLabel);

            _pathBox = new TextBox();
            _pathBox.Location = new Point(24, 40);
            _pathBox.Size = new Size(486, 25);
            _pathBox.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
            content.Controls.Add(_pathBox);

            _browseButton = new Button();
            _browseButton.Text = "Обзор…";
            _browseButton.Location = new Point(518, 38);
            _browseButton.Size = new Size(100, 28);
            _browseButton.Anchor = AnchorStyles.Top | AnchorStyles.Right;
            _browseButton.Click += delegate { OnBrowseClicked(); };
            content.Controls.Add(_browseButton);

            Label hint = new Label();
            hint.AutoSize = false;
            hint.Text = "Файлы программы, ярлык в меню «Пуск» и запись об удалении создаются автоматически.";
            hint.ForeColor = Color.FromArgb(100, 116, 139);
            hint.Location = new Point(24, 74);
            hint.Size = new Size(594, 20);
            hint.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
            content.Controls.Add(hint);

            _launchBox = new CheckBox();
            _launchBox.Text = "Запустить приложение после установки";
            _launchBox.AutoSize = true;
            _launchBox.Checked = true;
            _launchBox.Location = new Point(24, 112);
            content.Controls.Add(_launchBox);

            _desktopBox = new CheckBox();
            _desktopBox.Text = "Создать ярлык на рабочем столе";
            _desktopBox.AutoSize = true;
            _desktopBox.Location = new Point(24, 140);
            content.Controls.Add(_desktopBox);

            Label updateNote = new Label();
            updateNote.AutoSize = false;
            updateNote.ForeColor = Color.FromArgb(71, 85, 105);
            updateNote.Location = new Point(24, 180);
            updateNote.Size = new Size(594, 38);
            updateNote.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
            if (!string.IsNullOrEmpty(_installedVersion)
                && !string.Equals(_installedVersion, _version, StringComparison.OrdinalIgnoreCase))
            {
                updateNote.Text = "Установлена версия " + _installedVersion
                    + ". После установки будет версия " + _version
                    + ". Настройки в профиле пользователя сохранятся.";
            }
            else
            {
                updateNote.Text = "Обновления загружаются с GitHub и проверяются по SHA-256 и подписи RSA-PSS.";
            }
            content.Controls.Add(updateNote);

            _progressBar = new ProgressBar();
            _progressBar.Location = new Point(24, 224);
            _progressBar.Size = new Size(594, 16);
            _progressBar.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
            _progressBar.Visible = false;
            content.Controls.Add(_progressBar);

            _statusLabel = new Label();
            _statusLabel.AutoSize = false;
            _statusLabel.Location = new Point(24, 246);
            _statusLabel.Size = new Size(594, 34);
            _statusLabel.ForeColor = Color.FromArgb(71, 85, 105);
            _statusLabel.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
            content.Controls.Add(_statusLabel);

            // WinForms размещает Fill-панель раньше Top/Bottom. Поэтому панели
            // добавляем в порядке: содержимое, нижняя панель, шапка.
            Controls.Add(footer);
            Controls.Add(header);
        }

        private void LoadDefaultValues()
        {
            if (!string.IsNullOrWhiteSpace(_options.InstallDirectory))
            {
                _pathBox.Text = _options.InstallDirectory;
            }
            else
            {
                _pathBox.Text = _options.ResolveInstallDirectory();
            }
            bool? stored = InstallRegistry.ReadDesktopShortcutSetting();
            if (_options.DesktopSpecified)
            {
                _desktopBox.Checked = _options.DesktopShortcut;
            }
            else if (stored.HasValue)
            {
                _desktopBox.Checked = stored.Value;
            }
            else
            {
                _desktopBox.Checked = ProductShortcuts.Exists(ProductShortcuts.DesktopPath());
            }
            _launchBox.Checked = _options.LaunchSpecified ? _options.Launch : true;
            if (!string.IsNullOrEmpty(_installedVersion))
            {
                _statusLabel.Text = "Найдена установленная версия " + _installedVersion + ".";
            }
        }

        private void OnBrowseClicked()
        {
            if (_busy)
            {
                return;
            }
            using (FolderBrowserDialog dialog = new FolderBrowserDialog())
            {
                dialog.Description = "Выберите папку для установки Android Test Helper";
                dialog.ShowNewFolderButton = true;
                string current = _pathBox.Text.Trim();
                if (Directory.Exists(current))
                {
                    dialog.SelectedPath = current;
                }
                if (dialog.ShowDialog(this) != DialogResult.OK)
                {
                    return;
                }
                _pathBox.Text = dialog.SelectedPath;
            }
        }

        private void OnInstallClicked()
        {
            if (_busy || _finished)
            {
                return;
            }
            string raw = (_pathBox.Text ?? "").Trim().Trim('"');
            if (raw.Length == 0)
            {
                ShowError("Укажите папку установки.");
                return;
            }
            string directory;
            try
            {
                directory = Path.GetFullPath(Environment.ExpandEnvironmentVariables(raw));
            }
            catch (Exception exception)
            {
                ShowError("Некорректный путь установки: " + exception.Message);
                return;
            }
            if (IsUnsafeDirectory(directory))
            {
                ShowError("Выберите другую папку: установка в корень диска или папку Windows запрещена.");
                return;
            }
            if (File.Exists(directory))
            {
                ShowError("Путь установки занят файлом: " + directory);
                return;
            }
            if (Directory.Exists(directory)
                && !File.Exists(Path.Combine(directory, UpdateConstants.InstallStateFileName))
                && Directory.GetFileSystemEntries(directory).Length > 0)
            {
                DialogResult answer = MessageBox.Show(
                    this,
                    "Папка уже содержит файлы, не относящиеся к Android Test Helper. "
                    + "Установка может заменить одноимённые файлы. Продолжить?",
                    "Папка не пуста",
                    MessageBoxButtons.YesNo,
                    MessageBoxIcon.Warning,
                    MessageBoxDefaultButton.Button2);
                if (answer != DialogResult.Yes)
                {
                    return;
                }
            }

            _options.InstallDirectory = directory;
            _options.Launch = _launchBox.Checked;
            _options.LaunchSpecified = true;
            _options.DesktopShortcut = _desktopBox.Checked;
            _options.DesktopSpecified = true;
            _options.UpdateMode = _options.UpdateMode
                || File.Exists(Path.Combine(directory, UpdateConstants.InstallStateFileName));

            SetBusy(true);
            _progressBar.Style = ProgressBarStyle.Continuous;
            _progressBar.Value = 0;
            _progressBar.Visible = true;
            _statusLabel.Text = "Подготовка установки...";

            Thread thread = new Thread(delegate()
            {
                InstallOutcome outcome = null;
                Exception failure = null;
                try
                {
                    InstallerEngine engine = new InstallerEngine(
                        _options,
                        _log,
                        delegate(string message, long current, long total)
                        {
                            UpdateProgress(message, current, total);
                        });
                    outcome = engine.Run();
                }
                catch (Exception exception)
                {
                    failure = exception;
                }
                if (!IsDisposed)
                {
                    try
                    {
                        BeginInvoke(new Action(delegate
                        {
                            FinishInstallation(outcome, failure);
                        }));
                    }
                    catch
                    {
                        // Форма уже закрывается.
                    }
                }
            });
            thread.IsBackground = true;
            try
            {
                thread.SetApartmentState(ApartmentState.STA);
            }
            catch
            {
                // Некоторые среды не позволяют менять квартиру потока.
            }
            thread.Start();
        }

        private void UpdateProgress(string message, long current, long total)
        {
            if (IsDisposed || !IsHandleCreated)
            {
                return;
            }
            try
            {
                BeginInvoke(new Action(delegate
                {
                    if (IsDisposed)
                    {
                        return;
                    }
                    if (message != null)
                    {
                        _statusLabel.Text = message;
                    }
                    if (total > 0 && total <= int.MaxValue && current >= 0)
                    {
                        _progressBar.Style = ProgressBarStyle.Continuous;
                        _progressBar.Maximum = (int)total;
                        int value = (int)Math.Min(current, total);
                        if (value >= 0)
                        {
                            _progressBar.Value = Math.Min(value, _progressBar.Maximum);
                        }
                    }
                    else
                    {
                        _progressBar.Style = ProgressBarStyle.Marquee;
                    }
                }));
            }
            catch
            {
                // Форма уже закрывается.
            }
        }

        private void FinishInstallation(InstallOutcome outcome, Exception failure)
        {
            if (IsDisposed)
            {
                return;
            }
            if (failure != null)
            {
                ExitCodeValue = 1;
                SetBusy(false);
                _progressBar.Visible = false;
                _statusLabel.Text = "Установка не выполнена.";
                string message = failure.Message ?? failure.GetType().Name;
                MessageBox.Show(
                    this,
                    message,
                    "Ошибка установки",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                return;
            }

            _finished = true;
            _allowClose = true;
            ExitCodeValue = 0;
            SetBusy(false);
            _progressBar.Visible = false;
            _statusLabel.Text = "Установка завершена.";
            if (outcome != null && outcome.Warnings != null && outcome.Warnings.Count > 0)
            {
                MessageBox.Show(
                    this,
                    string.Join(Environment.NewLine, outcome.Warnings.ToArray()),
                    "Установка завершена",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Warning);
            }
            else if (outcome == null || !outcome.Launched)
            {
                MessageBox.Show(
                    this,
                    "Android Test Helper " + _version + " установлен.",
                    "Установка завершена",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Information);
            }
            Close();
        }

        private void OnCancelClicked()
        {
            if (_busy)
            {
                return;
            }
            if (!_finished)
            {
                ExitCodeValue = 1602;
            }
            _allowClose = true;
            Close();
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (_busy && !_allowClose)
            {
                e.Cancel = true;
                return;
            }
            base.OnFormClosing(e);
        }

        private void SetBusy(bool busy)
        {
            _busy = busy;
            _pathBox.Enabled = !busy;
            _browseButton.Enabled = !busy;
            _launchBox.Enabled = !busy;
            _desktopBox.Enabled = !busy;
            _installButton.Enabled = !busy && !_finished;
            _cancelButton.Enabled = !busy;
            if (_busy)
            {
                _installButton.Text = "Установка...";
            }
            else if (!_finished)
            {
                _installButton.Text = _options.UpdateMode ? "Обновить" : "Установить";
            }
        }

        private void ShowError(string message)
        {
            MessageBox.Show(
                this,
                message,
                "Android Test Helper",
                MessageBoxButtons.OK,
                MessageBoxIcon.Warning);
        }

        private static bool IsUnsafeDirectory(string directory)
        {
            string trimmed = directory.TrimEnd(
                Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            string root = Path.GetPathRoot(directory);
            if (!string.IsNullOrEmpty(root)
                && string.Equals(
                    trimmed,
                    root.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar),
                    StringComparison.OrdinalIgnoreCase))
            {
                return true;
            }
            string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            if (!string.IsNullOrEmpty(windows))
            {
                string windowsTrimmed = windows.TrimEnd(
                    Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                if (string.Equals(trimmed, windowsTrimmed, StringComparison.OrdinalIgnoreCase)
                    || PathSafety.IsInside(windows, directory))
                {
                    return true;
                }
            }
            return false;
        }
    }
}
