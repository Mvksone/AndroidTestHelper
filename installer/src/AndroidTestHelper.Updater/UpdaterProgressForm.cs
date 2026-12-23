using System;
using System.Drawing;
using System.Windows.Forms;

namespace AndroidTestHelper.Updater
{
    internal sealed class UpdaterProgressForm : Form
    {
        private Label _statusLabel;
        private ProgressBar _progressBar;
        private bool _allowClose;

        public UpdaterProgressForm()
        {
            Text = "Обновление Android Test Helper";
            Font = new Font("Segoe UI", 9.5F, FontStyle.Regular, GraphicsUnit.Point);
            BackColor = Color.White;
            ClientSize = new Size(480, 154);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            ControlBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            ShowInTaskbar = true;
            AutoScaleMode = AutoScaleMode.Dpi;
            AutoScaleDimensions = new SizeF(96F, 96F);

            Label title = new Label();
            title.AutoSize = true;
            title.Text = "Обновление Android Test Helper";
            title.Font = new Font("Segoe UI", 12F, FontStyle.Bold, GraphicsUnit.Point);
            title.Location = new Point(20, 18);
            Controls.Add(title);

            _statusLabel = new Label();
            _statusLabel.AutoSize = false;
            _statusLabel.Text = "Подготовка обновления...";
            _statusLabel.Location = new Point(22, 56);
            _statusLabel.Size = new Size(436, 24);
            _statusLabel.ForeColor = Color.FromArgb(71, 85, 105);
            Controls.Add(_statusLabel);

            _progressBar = new ProgressBar();
            _progressBar.Location = new Point(22, 92);
            _progressBar.Size = new Size(436, 18);
            _progressBar.Style = ProgressBarStyle.Marquee;
            _progressBar.MarqueeAnimationSpeed = 25;
            Controls.Add(_progressBar);

            Label note = new Label();
            note.AutoSize = true;
            note.Text = "Файлы обновления проверяются по SHA-256 и подписи RSA-PSS.";
            note.ForeColor = Color.FromArgb(100, 116, 139);
            note.Location = new Point(22, 122);
            Controls.Add(note);
        }

        public void ReportProgress(string message, long current, long total)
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
                    if (!string.IsNullOrEmpty(message))
                    {
                        _statusLabel.Text = message;
                    }
                    if (total > 0 && total <= int.MaxValue && current >= 0)
                    {
                        _progressBar.Style = ProgressBarStyle.Continuous;
                        _progressBar.Maximum = (int)total;
                        int value = (int)Math.Min(current, total);
                        _progressBar.Value = Math.Min(value, _progressBar.Maximum);
                    }
                    else
                    {
                        _progressBar.Style = ProgressBarStyle.Marquee;
                    }
                }));
            }
            catch
            {
                // Окно уже закрывается.
            }
        }

        public void Finish()
        {
            _allowClose = true;
            Close();
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (!_allowClose)
            {
                e.Cancel = true;
                return;
            }
            base.OnFormClosing(e);
        }
    }
}
