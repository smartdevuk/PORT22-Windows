"""PuTTY key compatibility using fresh test keys and an isolated SFTP server."""

import base64
import hashlib
import hmac
import secrets
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.argon2 import Argon2d, Argon2i, Argon2id
from loopback import Loopback
from paramiko import Message
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication, QFileDialog, QPushButton

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "port22"))
from app import Window, application
from connection import fingerprint, load_key
from store import Store
from widgets import ProfileDialog
from workspace_test import wait


def public_blob(key):
    line = key.public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
    )
    return base64.b64decode(line.split()[1])


def private_blob(key):
    msg = Message()
    if isinstance(key, ed25519.Ed25519PrivateKey):
        msg.add_string(key.private_bytes_raw())
    elif isinstance(key, rsa.RSAPrivateKey):
        n = key.private_numbers()
        for part in (n.d, n.p, n.q, n.iqmp):
            msg.add_mpint(part)
    else:
        msg.add_mpint(key.private_numbers().private_value)
    return msg.asbytes()


def ppk(key, version=3, password="", kdf=Argon2id, public=None):
    """Independent fixture writer based on the PuTTY manual, Appendix C."""
    public = public if public is not None else public_blob(key)
    algorithm = Message(public).get_binary()
    encryption = b"aes256-cbc" if password else b"none"
    # Preserve the comment as opaque bytes, including a non-UTF-8 Windows character.
    comment = b"Test: caf\xe9"
    lines = [
        f"PuTTY-User-Key-File-{version}: ".encode() + algorithm,
        b"Encryption: " + encryption,
        b"Comment: " + comment,
    ]

    def blob(name, data):
        chunks = [base64.b64encode(data[i : i + 48]) for i in range(0, len(data), 48)]
        lines.append(f"{name}-Lines: {len(chunks)}".encode())
        lines.extend(chunks)

    blob("Public", public)
    secret = password.encode()
    mac_key = b""
    if version == 2:
        mac_key = hashlib.sha1(b"putty-private-key-file-mac-key" + secret).digest()
        cipher_key = b"".join(
            hashlib.sha1(i.to_bytes(4, "big") + secret).digest() for i in range(2)
        )[:32]
        iv = bytes(16)
    elif password:
        salt = secrets.token_bytes(16)
        lines += [
            b"Key-Derivation: " + kdf.__name__.encode(),
            b"Argon2-Memory: 1024",
            b"Argon2-Passes: 2",
            b"Argon2-Parallelism: 1",
            b"Argon2-Salt: " + salt.hex().encode(),
        ]
        derived = kdf(
            salt=salt, length=80, iterations=2, lanes=1, memory_cost=1024
        ).derive(secret)
        cipher_key, iv, mac_key = derived[:32], derived[32:48], derived[48:]
    private = private_blob(key)
    if password:
        private += secrets.token_bytes(-len(private) % 16)
        writer = Cipher(algorithms.AES(cipher_key), modes.CBC(iv)).encryptor()
        blob("Private", writer.update(private) + writer.finalize())
    else:
        blob("Private", private)
    mac = hmac.new(mac_key, digestmod="sha1" if version == 2 else "sha256")
    for field in (algorithm, encryption, comment, public, private):
        mac.update(len(field).to_bytes(4, "big"))
        mac.update(field)
    lines.append(b"Private-MAC: " + mac.hexdigest().encode())
    return b"\r\n".join(lines) + b"\r\n"


class PuTTYKeys(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "Test key.ppk"

    def check_key(self, key, version, password, kdf=Argon2id):
        content = ppk(key, version, password, kdf)
        self.path.write_bytes(content)
        ask = Mock(return_value=password)
        loaded = load_key(self.path, ask)
        self.assertTrue(loaded.can_sign())
        self.assertEqual(loaded.asbytes(), public_blob(key))
        self.assertEqual(ask.call_count, int(bool(password)))
        self.assertEqual(content, self.path.read_bytes())
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_supported_key_types_and_versions(self):
        for key in (
            ed25519.Ed25519PrivateKey.generate(),
            rsa.generate_private_key(public_exponent=65537, key_size=2048),
            ec.generate_private_key(ec.SECP256R1()),
            ec.generate_private_key(ec.SECP384R1()),
            ec.generate_private_key(ec.SECP521R1()),
        ):
            for version in (2, 3):
                for password in ("", "temporary café"):
                    with self.subTest(
                        algorithm=Message(public_blob(key)).get_text(),
                        version=version,
                        protected=bool(password),
                    ):
                        self.check_key(key, version, password)

    def test_argon_flavours(self):
        for kdf in (Argon2d, Argon2i, Argon2id):
            with self.subTest(kdf=kdf.__name__):
                self.check_key(ed25519.Ed25519PrivateKey.generate(), 3, "test", kdf)

    def test_incorrect_or_cancelled_passphrase(self):
        for version in (2, 3):
            with self.subTest(version=version):
                self.path.write_bytes(
                    ppk(ed25519.Ed25519PrivateKey.generate(), version, "correct")
                )
                with self.assertRaisesRegex(ValueError, "(?i)passphrase"):
                    load_key(self.path, lambda: "wrong")
                with self.assertRaises(InterruptedError):
                    load_key(self.path, Mock(side_effect=InterruptedError))

    def test_detects_corruption_and_invalid_fields(self):
        key = ed25519.Ed25519PrivateKey.generate()
        for version in (2, 3):
            content = ppk(key, version)
            for broken in (
                content.replace(b"Test: ", b"Edited: "),
                content.replace(b"Private-Lines: 1", b"Private-Lines: 3"),
                content.replace(b"Encryption: none", b"Encryption: unknown"),
                content.split(b"Private-MAC:")[0],
                ppk(
                    key,
                    version,
                    public=public_blob(ed25519.Ed25519PrivateKey.generate()),
                ),
            ):
                with self.subTest(version=version):
                    self.path.write_bytes(broken)
                    with self.assertRaises(ValueError):
                        load_key(
                            self.path,
                            Mock(side_effect=AssertionError("Unexpected prompt")),
                        )

    def test_unsupported_resource_settings_rejected_before_prompt(self):
        content = ppk(ed25519.Ed25519PrivateKey.generate(), password="test")
        ask = Mock(side_effect=AssertionError("Unexpected prompt"))
        for field, value in (
            (b"Argon2-Memory: 1024", b"Argon2-Memory: 999999999"),
            (b"Argon2-Passes: 2", b"Argon2-Passes: 999999999"),
            (b"Argon2-Parallelism: 1", b"Argon2-Parallelism: 0"),
            (b"Key-Derivation: Argon2id", b"Key-Derivation: unknown"),
        ):
            with self.subTest(field=field):
                self.path.write_bytes(content.replace(field, value))
                with self.assertRaises(ValueError):
                    load_key(self.path, ask)


class PuTTYWorkspace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or application()

    def test_save_connect_and_download(self):
        srv = self.enterContext(Loopback())
        store = Store(srv.data)
        self.addCleanup(store.db.close)
        key = serialization.load_ssh_private_key(srv.client.read_bytes(), password=None)
        path = srv.root / "Temporary connection.ppk"
        password = secrets.token_urlsafe()
        path.write_bytes(ppk(key, password=password))
        (srv.remote / "check.txt").write_bytes(b"PPK transfer")
        win = Window(store)
        win.setAttribute(Qt.WA_DontShowOnScreen)
        win.show()
        self.addCleanup(win.close)
        errors = []
        win.alert = errors.append
        win.ask_key = Mock(return_value=password)
        win.trust = Mock(side_effect=lambda host, alg, fp: fp == fingerprint(srv.host))

        def new_profile(dialog):
            for field, editor in dialog.fields.items():
                editor.setText(srv.profile[field])
            dialog.port.setValue(srv.port)
            dialog.key.setText(str(srv.root))
            with patch.object(
                QFileDialog, "getOpenFileName", return_value=(str(path), "")
            ):
                dialog.pick()
            button = next(
                b
                for b in dialog.findChildren(QPushButton)
                if b.text() == "Save and connect"
            )
            button.click()
            self.assertTrue(dialog.connect_now, dialog.error.text())
            return dialog.result()

        with (
            patch.object(ProfileDialog, "exec_", new_profile),
            patch("workspace.download_dir", return_value=str(srv.local)),
            patch("paramiko.client.Agent") as agent,
        ):
            win.edit()
            wait(
                lambda: (
                    errors
                    or (win.session and not win.local.busy and not win.remote.busy)
                )
            )
            self.assertEqual(errors, [])
            agent.assert_not_called()
            win.ask_key.assert_called_once_with(path.name)
            win.trust.assert_called_once()
            self.assertEqual(srv.password_attempts, 0)
            [saved] = store.objects("profiles").values()
            self.assertEqual(saved["auth"], "key")
            self.assertEqual(saved["key"], str(path))
            self.assertNotIn(password, str(saved))
            win.remote.table.selectRow(0)
            win.remote.transfer.click()
            wait(lambda: not win.batch and not win.local.busy)
            self.assertEqual((srv.local / "check.txt").read_bytes(), b"PPK transfer")


if __name__ == "__main__":
    unittest.main()
