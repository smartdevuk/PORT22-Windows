"""Disposable SFTP fixture. Needs no Windows account, service or SSH configuration."""

import errno
import functools
import os
import posixpath
import secrets
import socket
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import paramiko
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class _Access(paramiko.ServerInterface):
    def __init__(self, fixture):
        self.fixture = fixture

    def get_allowed_auths(self, username):
        return "publickey,password"

    def check_auth_password(self, username, password):
        self.fixture.password_attempts += 1
        if username == self.fixture.user and password == self.fixture.password:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_auth_publickey(self, username, key):
        if username == self.fixture.user and key == self.fixture.identity:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        if kind == "session":
            limit = self.fixture.max_channels
            if limit and sum(t.is_alive() for t in self.fixture.subsystems) >= limit:
                return paramiko.OPEN_FAILED_RESOURCE_SHORTAGE
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED


class _File(paramiko.SFTPHandle):
    def __init__(self, path, flags, fixture):
        super().__init__(flags)
        self.fixture = fixture
        binary = getattr(os, "O_BINARY", 0)
        if flags & os.O_WRONLY:
            self.writefile = os.fdopen(os.open(path, flags | binary, 0o600), "wb")
        else:
            self.readfile = path.open("rb")

    def read(self, offset, length):
        if self.fixture.delay:
            time.sleep(self.fixture.delay)
        if self.fixture.read_limit:
            length = min(length, self.fixture.read_limit)
        return super().read(offset, length)

    def write(self, offset, data):
        if self.fixture.delay:
            time.sleep(self.fixture.delay)
        if offset <= self.fixture.fail_write_at < offset + len(data):
            return paramiko.SFTP_FAILURE
        return super().write(offset, data)


def _operation(method):
    @functools.wraps(method)
    def invoke(self, path, *args):
        try:
            result = method(self, self.resolve(path), *args)
            return paramiko.SFTP_OK if result is None else result
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    return invoke


class _Files(paramiko.SFTPServerInterface):
    def __init__(self, server):
        super().__init__(server)
        self.fixture = server.fixture

    def session_started(self):
        self.fixture.subsystems.append(threading.current_thread())

    def canonicalize(self, path):
        return posixpath.normpath("/" + path.lstrip("/"))

    def resolve(self, path):
        root = self.fixture.remote
        if "\\" in path or ":" in path:
            raise PermissionError(errno.EACCES, "Invalid path")
        local = (root / self.canonicalize(path).lstrip("/")).resolve()
        if not local.is_relative_to(root):
            raise PermissionError(errno.EACCES, "Outside test folder")
        return local

    @_operation
    def stat(self, path):
        return paramiko.SFTPAttributes.from_stat(path.stat())

    lstat = stat

    @_operation
    def list_folder(self, path):
        return [
            paramiko.SFTPAttributes.from_stat(item.lstat(), item.name)
            for item in path.iterdir()
        ]

    @_operation
    def open(self, path, flags, attr):
        return _File(path, flags, self.fixture)

    @_operation
    def mkdir(self, path, attr):
        path.mkdir()

    @_operation
    def chattr(self, path, attr):
        paramiko.SFTPServer.set_file_attr(path, attr)

    @_operation
    def remove(self, path):
        path.unlink()

    @_operation
    def rmdir(self, path):
        path.rmdir()

    @_operation
    def rename(self, path, destination):
        target = self.resolve(destination)
        if target.exists():
            return paramiko.SFTP_FAILURE
        path.rename(target)

    @_operation
    def posix_rename(self, path, destination):
        if not self.fixture.can_replace:
            return paramiko.SFTP_OP_UNSUPPORTED
        path.replace(self.resolve(destination))


class Loopback:
    """Use with Loopback() as srv. SFTP / maps to srv.remote. Delay is per I/O."""

    def __init__(self, delay=0, passphrase=None):
        self.delay = delay
        self.passphrase = passphrase
        self.can_replace = True
        self.read_limit = None
        self.fail_write_at = -1
        self.max_channels = None

    def __enter__(self):
        self.temp = TemporaryDirectory(prefix="port22-")
        self.root = Path(self.temp.name).resolve()
        self.local = self.root / "Downloads"
        self.remote = self.root / "remote"
        self.data = self.root / "state"
        for folder in self.local, self.remote, self.data:
            folder.mkdir()
        self.host = paramiko.RSAKey.generate(2048)
        self.client = self.root / "id_ed25519"
        encryption = (
            serialization.BestAvailableEncryption(self.passphrase.encode())
            if self.passphrase
            else serialization.NoEncryption()
        )
        self.client.write_bytes(
            Ed25519PrivateKey.generate().private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.OpenSSH,
                encryption,
            )
        )
        self.identity = paramiko.Ed25519Key.from_private_key_file(
            str(self.client), password=self.passphrase
        )
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.listener.settimeout(0.1)
        self.user = "studio"
        self.password = secrets.token_urlsafe()
        self.password_attempts = 0
        self.port = self.listener.getsockname()[1]
        self.profile = dict(
            id="loopback",
            name="Studio",
            host="127.0.0.1",
            port=self.port,
            user=self.user,
            auth="key",
            key=str(self.client),
            remote="/",
        )
        self.transports = []
        self.subsystems = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()
        return self

    def seed(self, store):
        """Prepare a fresh UI profile. Only pre-trust the server in this temporary state."""
        if store.path.resolve() != self.data:
            raise ValueError("Use Store(srv.data) to avoid modifying live profiles")
        store.save("profiles", self.profile["id"], self.profile)
        store.save("settings", "last_local:" + self.profile["id"], str(self.local))
        known = paramiko.HostKeys()
        known.add(f"[127.0.0.1]:{self.port}", self.host.get_name(), self.host)
        known.save(str(self.data / "known_hosts"))

    def _serve(self):
        while self.listener.fileno() >= 0:
            try:
                connection, _ = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            transport = paramiko.Transport(connection)
            self.transports.append(transport)
            transport.add_server_key(self.host)
            transport.set_subsystem_handler("sftp", paramiko.SFTPServer, _Files)
            transport.start_server(event=threading.Event(), server=_Access(self))

    def __exit__(self, *exc):
        self.listener.close()
        self.thread.join(2)
        for transport in self.transports:
            transport.close()
        # A crashed client may leave pending writes and open Windows handles.
        for thread in self.subsystems:
            thread.join(3)
        self.temp.cleanup()
