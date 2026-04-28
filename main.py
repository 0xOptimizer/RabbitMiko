import sys
import os
import threading
from pathlib import Path, PurePosixPath

from dotenv import load_dotenv
import paramiko

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QListWidget, QListWidgetItem, QProgressBar,
    QMessageBox, QDialog, QDialogButtonBox, QFrame, QAbstractItemView,
    QTextEdit, QSizePolicy
)
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont

load_dotenv()

SSH_HOST = os.getenv("SSH_HOST", "")
SSH_PORT = int(os.getenv("SSH_PORT", "22"))
SSH_USER = os.getenv("SSH_USER", "")
SSH_PASSWORD = os.getenv("SSH_PASSWORD", "")
DESTINATION_PATH = os.getenv("DESTINATION_PATH", "/var/www/imports")


def format_size(size_bytes):
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 ** 2:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 ** 3:
        return f"{size_bytes / (1024 ** 2):.1f} MB"
    return f"{size_bytes / (1024 ** 3):.2f} GB"


class TransferWorker(QThread):
    progress = Signal(int, int, int)
    file_status = Signal(int, str)
    conflict_detected = Signal(int, str)
    log_message = Signal(str)
    all_done = Signal()

    def __init__(self, files, host, port, user, password, dest_path):
        super().__init__()
        self.files = files
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.dest_path = dest_path
        self._conflict_event = threading.Event()
        self._conflict_result = None
        self._stop_requested = False

    def resolve_conflict(self, result):
        self._conflict_result = result
        self._conflict_event.set()

    def stop(self):
        self._stop_requested = True

    def run(self):
        client = None
        sftp = None
        try:
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            client.connect(
                hostname=self.host,
                port=self.port,
                username=self.user,
                password=self.password,
                timeout=10
            )
            sftp = client.open_sftp()
            self.log_message.emit(f"Connected to {self.host}:{self.port} as {self.user}")

            for i, filepath in enumerate(self.files):
                if self._stop_requested:
                    self.log_message.emit("Transfer cancelled by user.")
                    break

                local_path = Path(filepath)
                if not local_path.is_file():
                    self.file_status.emit(i, "Not found")
                    self.log_message.emit(f"Skipped (not found): {local_path.name}")
                    continue

                remote_path = str(PurePosixPath(self.dest_path) / local_path.name)
                self.file_status.emit(i, "Checking...")

                file_exists = False
                try:
                    sftp.stat(remote_path)
                    file_exists = True
                except FileNotFoundError:
                    pass
                except IOError:
                    pass

                if file_exists:
                    self._conflict_event.clear()
                    self._conflict_result = None
                    self.conflict_detected.emit(i, local_path.name)
                    resolved = self._conflict_event.wait(timeout=300)
                    if not resolved or self._conflict_result == "skip":
                        self.file_status.emit(i, "Skipped")
                        self.log_message.emit(f"Skipped: {local_path.name}")
                        continue

                self.file_status.emit(i, "Transferring...")
                total_size = local_path.stat().st_size

                def make_callback(idx, tot):
                    def callback(sent, total):
                        self.progress.emit(idx, sent, tot)
                    return callback

                try:
                    sftp.put(
                        str(local_path),
                        remote_path,
                        callback=make_callback(i, total_size)
                    )
                    self.file_status.emit(i, "Done")
                    self.log_message.emit(
                        f"Transferred: {local_path.name} ({format_size(total_size)})"
                    )
                except Exception as e:
                    self.file_status.emit(i, "Error")
                    self.log_message.emit(f"Error on {local_path.name}: {e}")

        except Exception as e:
            self.log_message.emit(f"Connection failed: {e}")
        finally:
            if sftp:
                try:
                    sftp.close()
                except Exception:
                    pass
            if client:
                try:
                    client.close()
                except Exception:
                    pass
            self.all_done.emit()


class DropZone(QFrame):
    files_dropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setMinimumHeight(130)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._build_ui()
        self._set_idle_style()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignCenter)
        layout.setSpacing(6)

        self.main_label = QLabel("Drop files here")
        self.main_label.setAlignment(Qt.AlignCenter)
        font = QFont("Segoe UI", 13)
        self.main_label.setFont(font)

        self.sub_label = QLabel("Multiple files supported")
        self.sub_label.setAlignment(Qt.AlignCenter)

        layout.addWidget(self.main_label)
        layout.addWidget(self.sub_label)

    def _set_idle_style(self):
        self.setStyleSheet("""
            DropZone {
                border: 2px dashed #45475a;
                border-radius: 10px;
                background: #181825;
            }
        """)
        self.main_label.setStyleSheet("color: #6c7086;")
        self.sub_label.setStyleSheet("color: #45475a; font-size: 11px;")

    def _set_hover_style(self):
        self.setStyleSheet("""
            DropZone {
                border: 2px dashed #7aa2f7;
                border-radius: 10px;
                background: #1e2040;
            }
        """)
        self.main_label.setStyleSheet("color: #7aa2f7;")
        self.sub_label.setStyleSheet("color: #89b4fa; font-size: 11px;")

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._set_hover_style()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self._set_idle_style()

    def dropEvent(self, event):
        self._set_idle_style()
        urls = event.mimeData().urls()
        paths = [u.toLocalFile() for u in urls if u.isLocalFile()]
        files = [p for p in paths if Path(p).is_file()]
        if files:
            self.files_dropped.emit(files)
        event.acceptProposedAction()


class FileListItem(QWidget):
    def __init__(self, filepath, parent=None):
        super().__init__(parent)
        self.filepath = filepath
        path = Path(filepath)
        size = path.stat().st_size if path.exists() else 0

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 5, 10, 5)
        layout.setSpacing(10)

        self.name_label = QLabel(path.name)
        self.name_label.setMinimumWidth(180)
        self.name_label.setStyleSheet("color: #cdd6f4; font-size: 12px;")

        self.size_label = QLabel(format_size(size))
        self.size_label.setFixedWidth(72)
        self.size_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.size_label.setStyleSheet("color: #6c7086; font-size: 11px;")

        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedWidth(130)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setStyleSheet("""
            QProgressBar {
                border-radius: 3px;
                background: #313244;
            }
            QProgressBar::chunk {
                background: #7aa2f7;
                border-radius: 3px;
            }
        """)

        self.status_label = QLabel("Queued")
        self.status_label.setFixedWidth(90)
        self.status_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._set_status_style("Queued")

        layout.addWidget(self.name_label, 1)
        layout.addWidget(self.size_label)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.status_label)

    def _set_status_style(self, text):
        colors = {
            "Done": "#a6e3a1",
            "Skipped": "#f9e2af",
            "Error": "#f38ba8",
            "Not found": "#f38ba8",
            "Transferring...": "#89dceb",
            "Checking...": "#cba6f7",
        }
        color = colors.get(text, "#6c7086")
        self.status_label.setStyleSheet(
            f"color: {color}; font-size: 11px;"
        )

    def set_status(self, text):
        self.status_label.setText(text)
        self._set_status_style(text)
        if text == "Done":
            self.progress_bar.setValue(100)

    def set_progress(self, sent, total):
        if total > 0:
            pct = int((sent / total) * 100)
            self.progress_bar.setValue(pct)
            self.status_label.setText(f"{pct}%")
            self._set_status_style("Transferring...")


class ConflictDialog(QDialog):
    def __init__(self, filename, parent=None):
        super().__init__(parent)
        self.setWindowTitle("File Already Exists")
        self.setModal(True)
        self.setMinimumWidth(360)
        self._result = "skip"

        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        layout.setContentsMargins(20, 20, 20, 20)

        msg = QLabel(
            f"<b>{filename}</b> already exists at the destination.<br>"
            "What would you like to do?"
        )
        msg.setWordWrap(True)
        layout.addWidget(msg)

        buttons = QDialogButtonBox()
        overwrite_btn = buttons.addButton("Overwrite", QDialogButtonBox.AcceptRole)
        skip_btn = buttons.addButton("Skip", QDialogButtonBox.RejectRole)
        overwrite_btn.clicked.connect(lambda: self._set("overwrite"))
        skip_btn.clicked.connect(lambda: self._set("skip"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _set(self, value):
        self._result = value

    def get_result(self):
        return self._result


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("SSH File Exporter")
        self.setMinimumSize(720, 580)
        self._file_items = []
        self._worker = None
        self._build_ui()
        self._apply_theme()
        self._check_config()

    def _check_config(self):
        missing = [k for k, v in {
            "SSH_HOST": SSH_HOST,
            "SSH_USER": SSH_USER,
            "SSH_PASSWORD": SSH_PASSWORD,
        }.items() if not v]
        if missing:
            self._log(f"Missing .env values: {', '.join(missing)}. Transfer disabled.")
            self.transfer_btn.setEnabled(False)
        else:
            self._log(f"Config loaded. Ready to transfer to {SSH_HOST}:{SSH_PORT}{DESTINATION_PATH}")

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setSpacing(10)
        root.setContentsMargins(16, 14, 16, 14)

        info_label = QLabel(
            f"Host: {SSH_HOST or 'not set'}   |   "
            f"User: {SSH_USER or 'not set'}   |   "
            f"Destination: {DESTINATION_PATH}"
        )
        info_label.setStyleSheet("color: #585b70; font-size: 11px;")
        root.addWidget(info_label)

        self.drop_zone = DropZone()
        self.drop_zone.files_dropped.connect(self._add_files)
        root.addWidget(self.drop_zone)

        self.file_list = QListWidget()
        self.file_list.setSelectionMode(QAbstractItemView.NoSelection)
        self.file_list.setFocusPolicy(Qt.NoFocus)
        self.file_list.setMinimumHeight(200)
        self.file_list.setStyleSheet("""
            QListWidget {
                background: #181825;
                border: 1px solid #313244;
                border-radius: 8px;
                outline: none;
            }
            QListWidget::item {
                border-bottom: 1px solid #1e1e2e;
            }
            QListWidget::item:selected {
                background: transparent;
            }
        """)
        root.addWidget(self.file_list)

        btn_row = QHBoxLayout()
        self.clear_btn = QPushButton("Clear List")
        self.clear_btn.setObjectName("secondary")
        self.clear_btn.clicked.connect(self._clear_files)

        self.transfer_btn = QPushButton("Transfer Files")
        self.transfer_btn.setObjectName("primary")
        self.transfer_btn.clicked.connect(self._start_transfer)

        btn_row.addWidget(self.clear_btn)
        btn_row.addStretch()
        btn_row.addWidget(self.transfer_btn)
        root.addLayout(btn_row)

        self.log_area = QTextEdit()
        self.log_area.setReadOnly(True)
        self.log_area.setFixedHeight(90)
        self.log_area.setStyleSheet("""
            QTextEdit {
                background: #11111b;
                border: 1px solid #313244;
                border-radius: 6px;
                color: #6c7086;
                font-size: 11px;
                font-family: Consolas, monospace;
                padding: 4px;
            }
        """)
        root.addWidget(self.log_area)

    def _apply_theme(self):
        self.setStyleSheet("""
            QMainWindow, QWidget {
                background: #1e1e2e;
                color: #cdd6f4;
                font-family: "Segoe UI", sans-serif;
                font-size: 12px;
            }
            QPushButton {
                border: none;
                border-radius: 6px;
                padding: 8px 20px;
                font-size: 12px;
            }
            QPushButton#secondary {
                background: #313244;
                color: #cdd6f4;
            }
            QPushButton#secondary:hover { background: #45475a; }
            QPushButton#secondary:disabled { background: #1e1e2e; color: #45475a; }
            QPushButton#primary {
                background: #7aa2f7;
                color: #1e1e2e;
                font-weight: bold;
            }
            QPushButton#primary:hover { background: #89b4fa; }
            QPushButton#primary:disabled { background: #313244; color: #45475a; }
            QDialog {
                background: #1e1e2e;
            }
            QDialogButtonBox QPushButton {
                background: #313244;
                color: #cdd6f4;
                min-width: 80px;
            }
            QDialogButtonBox QPushButton:hover { background: #45475a; }
        """)

    def _add_files(self, paths):
        existing = {item.filepath for item in self._file_items}
        added = 0
        for path in paths:
            if path in existing:
                continue
            widget = FileListItem(path)
            item = QListWidgetItem(self.file_list)
            item.setSizeHint(widget.sizeHint())
            self.file_list.addItem(item)
            self.file_list.setItemWidget(item, widget)
            self._file_items.append(widget)
            added += 1
        if added:
            self._log(f"Added {added} file(s). Queue: {len(self._file_items)}")
        dupes = len(paths) - added
        if dupes:
            self._log(f"Skipped {dupes} duplicate(s).")

    def _clear_files(self):
        if self._worker and self._worker.isRunning():
            self._log("Cannot clear while a transfer is running.")
            return
        self.file_list.clear()
        self._file_items.clear()
        self._log("File list cleared.")

    def _start_transfer(self):
        if not self._file_items:
            QMessageBox.warning(self, "No Files", "Add files to transfer first.")
            return
        if self._worker and self._worker.isRunning():
            return

        for item in self._file_items:
            item.set_status("Queued")
            item.progress_bar.setValue(0)

        files = [item.filepath for item in self._file_items]
        self._worker = TransferWorker(
            files, SSH_HOST, SSH_PORT, SSH_USER, SSH_PASSWORD, DESTINATION_PATH
        )
        self._worker.progress.connect(self._on_progress)
        self._worker.file_status.connect(self._on_file_status)
        self._worker.conflict_detected.connect(self._on_conflict)
        self._worker.log_message.connect(self._log)
        self._worker.all_done.connect(self._on_all_done)

        self.transfer_btn.setEnabled(False)
        self.clear_btn.setEnabled(False)
        self._worker.start()

    def _on_progress(self, idx, sent, total):
        if 0 <= idx < len(self._file_items):
            self._file_items[idx].set_progress(sent, total)

    def _on_file_status(self, idx, status):
        if 0 <= idx < len(self._file_items):
            self._file_items[idx].set_status(status)

    def _on_conflict(self, idx, filename):
        dialog = ConflictDialog(filename, self)
        dialog.exec()
        self._worker.resolve_conflict(dialog.get_result())

    def _on_all_done(self):
        self.transfer_btn.setEnabled(True)
        self.clear_btn.setEnabled(True)
        done = sum(1 for i in self._file_items if i.status_label.text() == "Done")
        skipped = sum(1 for i in self._file_items if i.status_label.text() == "Skipped")
        errors = sum(1 for i in self._file_items if i.status_label.text() in ("Error", "Not found"))
        self._log(f"Session finished. Done: {done}, Skipped: {skipped}, Errors: {errors}")

    def closeEvent(self, event):
        if self._worker and self._worker.isRunning():
            self._worker.stop()
            self._worker.resolve_conflict("skip")
            self._worker.wait(3000)
        event.accept()

    def _log(self, message):
        self.log_area.append(message)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())