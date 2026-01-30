import os
import sys
import paramiko
import json
from pathlib import Path
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout,
    QLineEdit, QPushButton, QLabel, QFileDialog, QProgressBar, QMessageBox
)

class TransferWorker(QThread):
    progress = Signal(int)
    done = Signal(str)
    error = Signal(str)

    def __init__(self, mode, host, port, username, password, local_path, remote_path):
        super().__init__()
        self.mode = mode  # "upload" or "download"
        self.host = host
        self.port = int(port)
        self.username = username
        self.password = password
        self.local_path = local_path
        self.remote_path = remote_path

    # TODO: make the code clean and easy, it's ugly now
    def _sftp_mkdirs(self, sftp, remote_path, created):
        remote_path = remote_path.rstrip("/")
        if not remote_path:
            return
        path = ""
        for part in remote_path.split("/"):
            if part == "":
                continue
            if path in ("", "/"):
                path = f"/{part}" if remote_path.startswith("/") else part
            else:
                path = f"{path}/{part}"
            if path in created:
                continue
            try:
                sftp.stat(path)
            except Exception:
                sftp.mkdir(path)
            created.add(path)
    
    def upload_file(self, sftp, local_path, remote_path):
        size = os.path.getsize(local_path)
        def cb(x, y):
            total = y if y else size
            pct = int(min(100, (x / total) * 100))
            self.progress.emit(pct)
        sftp.put(local_path, remote_path, callback=cb)
        self.progress.emit(100)

    def upload_folder(self, sftp, local_path, remote_path):
        # TODO: different progress logic in upload_folder 
        # optimize the recursive code 
        local_path = os.path.abspath(local_path)
        created = set()
        self._sftp_mkdirs(sftp, remote_path, created)
        base_remote = remote_path.rstrip("/")
        for root, _dirs, files in os.walk(local_path):
            rel = os.path.relpath(root, local_path)
            rel = "" if rel == "." else rel.replace(os.sep, "/")
            remote_dir = base_remote if not rel else f"{base_remote}/{rel}"
            self._sftp_mkdirs(sftp, remote_dir, created)
            for name in files:
                local_file = os.path.join(root, name)
                remote_file = f"{remote_dir}/{name}"
                self.upload_file(sftp, local_file, remote_file)

    def download_file(self, sftp, remote_path, local_path):
        try:
            size = sftp.stat(remote_path).st_size
        except Exception:
            size = None

        def cb(x, y):
            total = y if y else (size if size else 1)
            pct = int(min(100, (x / total) * 100))
            self.progress.emit(pct)

        os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
        sftp.get(remote_path, local_path, callback=cb)
        self.progress.emit(100)

    def download_folder(self, sftp, remote_path, local_path):
        import stat
        remote_path = remote_path.rstrip("/")
        local_path = os.path.abspath(local_path)
        stack = [(remote_path, local_path)]
        while stack:
            rdir, ldir = stack.pop()
            os.makedirs(ldir, exist_ok=True)
            for entry in sftp.listdir_attr(rdir):
                rpath = f"{rdir}/{entry.filename}"
                lpath = os.path.join(ldir, entry.filename)
                if stat.S_ISDIR(entry.st_mode):
                    stack.append((rpath, lpath))
                else:
                    self.download_file(sftp, rpath, lpath)
    
    def run(self):
        try:
            ssh = paramiko.SSHClient()
            ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            ssh.connect(self.host, port=self.port, username=self.username, password=self.password, timeout=10)

            sftp = ssh.open_sftp()
            if self.mode == "upload":
                p = Path(self.local_path)     
                if not p.exists():
                    raise FileNotFoundError("找不到路径文件或文件夹")
                elif p.is_dir():
                    self.upload_folder(sftp, self.local_path, self.remote_path)
                else:
                    self.upload_file(sftp, self.local_path, self.remote_path)

                self.done.emit(f"Uploaded to {self.remote_path}")

            else:  # download
                if os.path.exists(self.local_path):
                    raise FileExistsError("本地路径已存在，请选择其他路径")
                import stat
                rstat = sftp.stat(self.remote_path)
                if stat.S_ISDIR(rstat.st_mode):
                    self.download_folder(sftp, self.remote_path, self.local_path)
                else:
                    local_path = self.local_path
                    if os.path.isdir(local_path):
                        local_path = os.path.join(local_path, os.path.basename(self.remote_path))
                    self.download_file(sftp, self.remote_path, local_path)
                self.done.emit(f"Downloaded to {self.local_path}")

            sftp.close()
            ssh.close()

        except Exception as e:
            # 
            self.error.emit(str(e))

class App(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Simple SCP-like Transfer (SFTP)")
        self.resize(720, 220)

        layout = QVBoxLayout()

        self.host = QLineEdit()
        self.host.setPlaceholderText("Host (e.g. 1.2.3.4)")
        self.port = QLineEdit("22")
        self.user = QLineEdit()
        self.user.setPlaceholderText("Username")
        self.pwd = QLineEdit()
        self.pwd.setPlaceholderText("Password (or use key version later)")
        self.pwd.setEchoMode(QLineEdit.Password)
        self.load_defaults_from_json(os.path.join(os.path.dirname(__file__), "config.json"))

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Host"))
        row1.addWidget(self.host)
        row1.addWidget(QLabel("Port"))
        row1.addWidget(self.port)
        layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("User"))
        row2.addWidget(self.user)
        row2.addWidget(QLabel("Pass"))
        row2.addWidget(self.pwd)
        layout.addLayout(row2)

        self.local = QLineEdit()
        self.local.setPlaceholderText("Local path")
        btn_local = QPushButton("Choose Local…")
        btn_local.clicked.connect(self.pick_local)

        self.remote = QLineEdit()
        self.remote.setPlaceholderText("Remote path (e.g. /home/xxx/file.bin)")

        row3 = QHBoxLayout()
        row3.addWidget(QLabel("Local"))
        row3.addWidget(self.local)
        row3.addWidget(btn_local)
        layout.addLayout(row3)

        row4 = QHBoxLayout()
        row4.addWidget(QLabel("Remote"))
        row4.addWidget(self.remote)
        layout.addLayout(row4)

        self.progress = QProgressBar()
        layout.addWidget(self.progress)

        # TODO: add the file tree of server 
        # could change path in 
        btns = QHBoxLayout()
        self.btn_up = QPushButton("Upload")
        self.btn_down = QPushButton("Download")
        self.btn_up.clicked.connect(lambda: self.start("upload"))
        self.btn_down.clicked.connect(lambda: self.start("download"))
        btns.addWidget(self.btn_up)
        btns.addWidget(self.btn_down)
        layout.addLayout(btns)

        self.setLayout(layout)
        self.worker = None

    def load_defaults_from_json(self, path):
        if not os.path.isfile(path):
            return False
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return False

        if isinstance(data, dict) and isinstance(data.get("meta"), dict):
            data = data["meta"]
        if not isinstance(data, dict):
            return False

        host = data.get("host")
        port = data.get("port")
        user = data.get("username")
        password = data.get("password")
        
        if host is not None:
            self.host.setText(str(host))
        if port is not None:
            self.port.setText(str(port))
        if user is not None:
            self.user.setText(str(user))
        if password is not None:
            self.pwd.setText(str(password))
            
        return True

    def pick_local(self):
        path, _ = QFileDialog.getOpenFileName(self, "Select file")
        if path:
            self.local.setText(path)

    def start(self, mode):
        host = self.host.text().strip()
        port = self.port.text().strip()
        user = self.user.text().strip()
        pwd = self.pwd.text()
        local = self.local.text().strip()
        remote = self.remote.text().strip()

        if not all([host, port, user, local, remote]):
            QMessageBox.warning(self, "Missing", "Please fill host/port/user/local/remote.")
            return

        # download 时 local 更合理是保存路径：这里如果用户选的是文件，则直接用；也可以改成 save dialog
        self.progress.setValue(0)
        self.btn_up.setEnabled(False)
        self.btn_down.setEnabled(False)

        self.worker = TransferWorker(mode, host, port, user, pwd, local, remote)
        self.worker.progress.connect(self.progress.setValue)
        self.worker.done.connect(self.on_done)
        self.worker.error.connect(self.on_err)
        self.worker.start()

    def on_done(self, msg):
        self.btn_up.setEnabled(True)
        self.btn_down.setEnabled(True)
        QMessageBox.information(self, "Done", msg)

    def on_err(self, msg):
        self.btn_up.setEnabled(True)
        self.btn_down.setEnabled(True)
        QMessageBox.critical(self, "Error", msg)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    w = App()
    w.show()
    sys.exit(app.exec())
