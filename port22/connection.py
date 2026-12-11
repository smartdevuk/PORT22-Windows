"""SSH identity loading and verified SFTP sessions."""

import base64
import hashlib
import io
import os
import socket
import tempfile
import threading
from pathlib import Path

import paramiko
from cryptography.hazmat.primitives import serialization as keys
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from ppk import load_ppk


def fingerprint(key):
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def load_key(filename, ask_secret):
    file = Path(filename).expanduser()
    with file.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("This file is too large to be an SSH private key.")
    raw = raw.removeprefix(b"\xef\xbb\xbf")
    if raw.startswith(b"PuTTY-User-Key-File-"):
        private = load_ppk(raw, ask_secret)
    else:
        private = _load_openssh_or_pem(raw, ask_secret)
    return _paramiko_key(private)


def _load_openssh_or_pem(raw, ask_secret):
    loader = (
        keys.load_ssh_private_key
        if b"BEGIN OPENSSH PRIVATE KEY" in raw
        else keys.load_pem_private_key
    )
    if b"PRIVATE KEY-----" not in raw:
        raise ValueError(
            "Choose the private key file. A .pub file only contains the public key."
        )
    try:
        return loader(raw, password=None)
    except (TypeError, ValueError) as error:
        if not any(
            word in str(error).lower()
            for word in ("password", "encrypted", "protected")
        ):
            raise ValueError(
                "This private key could not be read. Choose a PuTTY, OpenSSH or PEM key."
            ) from error
        try:
            return loader(raw, password=ask_secret().encode())
        except (TypeError, ValueError) as wrong:
            raise ValueError(
                "Could not unlock the private key. Check the passphrase."
            ) from wrong


def _paramiko_key(private):
    for kind, implementation in (
        (rsa.RSAPrivateKey, paramiko.RSAKey),
        (ed25519.Ed25519PrivateKey, paramiko.Ed25519Key),
        (ec.EllipticCurvePrivateKey, paramiko.ECDSAKey),
    ):
        if isinstance(private, kind):
            data = private.private_bytes(
                keys.Encoding.PEM, keys.PrivateFormat.OpenSSH, keys.NoEncryption()
            )
            return implementation.from_private_key(io.StringIO(data.decode()))
    raise ValueError("Choose an Ed25519, RSA or ECDSA SSH key.")


class Trust(paramiko.MissingHostKeyPolicy):
    def __init__(self, filename, ask):
        self.filename = filename
        self.ask = ask

    def missing_host_key(self, client, hostname, key):
        if self.ask is None or not self.ask(hostname, key.get_name(), fingerprint(key)):
            raise ValueError(
                "Connection stopped. The server fingerprint was not trusted."
            )
        known = client.get_host_keys()
        known.add(hostname, key.get_name(), key)
        fd, name = tempfile.mkstemp(dir=self.filename.parent)
        os.close(fd)
        try:
            known.save(name)
            os.replace(name, self.filename)
        finally:
            Path(name).unlink(missing_ok=True)


class Session:
    def __init__(self, profile, identity, directory):
        self.profile, self.identity, self.directory = profile, identity, directory
        self.lock = threading.Lock()
        self.client = None
        self.closed = False

    def connect(self, ask=None):
        with self.lock:
            if self.closed:
                raise ConnectionError("Disconnected.")
            if self.client:
                t = self.client.get_transport()
                if t and t.is_active() and t.is_authenticated():
                    return t
                self.client.close()
            known = self.directory / "known_hosts"
            client = paramiko.SSHClient()
            # Keep a site's approved identity independent of other applications.
            if known.is_file():
                client.load_host_keys(str(known))
            client.set_missing_host_key_policy(Trust(known, ask))
            # Only consult the Windows agent when the profile explicitly opts in.
            agent = self.profile.get("auth") == "agent"
            identity = None if agent else self.identity
            try:
                client.connect(
                    self.profile["host"],
                    port=self.profile["port"],
                    username=self.profile["user"],
                    pkey=None if isinstance(identity, str) else identity,
                    password=identity if isinstance(identity, str) else None,
                    allow_agent=agent,
                    look_for_keys=False,
                    timeout=12,
                    banner_timeout=15,
                    auth_timeout=18,
                )
                transport = client.get_transport()
                transport.set_keepalive(15)
                self.client = client
                return transport
            except BaseException as error:
                client.close()
                if agent and (
                    isinstance(error, paramiko.AuthenticationException)
                    or str(error) == "No authentication methods available"
                ):
                    raise AgentSignInError(
                        "SSH agent sign-in failed. Check the username and load your "
                        "key in Pageant or the Windows OpenSSH agent. In Pageant, "
                        "choose Add Key and select your .ppk file."
                    ) from error
                raise

    def channel(self):
        transport = self.connect()
        ch = transport.open_session(timeout=15)
        try:
            ch.settimeout(30)
            ch.invoke_subsystem("sftp")
            return paramiko.SFTPClient(ch)
        except BaseException:
            ch.close()
            raise

    def close(self):
        with self.lock:
            self.closed = True
            if self.client:
                self.client.close()
            self.identity = None


class AgentSignInError(paramiko.AuthenticationException):
    """An agent authentication failure should stop retries and keep its guidance."""


def describe(error):
    if isinstance(error, paramiko.BadHostKeyException):
        return (
            "Server identity has changed. Connection blocked.\n\n"
            f"Saved   {fingerprint(error.expected_key)}\n"
            f"Received   {fingerprint(error.key)}\n\n"
            "Verify the fingerprint with the server administrator before updating known_hosts."
        )
    if isinstance(error, AgentSignInError):
        return str(error)
    if isinstance(error, paramiko.AuthenticationException):
        return "Sign-in failed. Check the username, authentication method and key or password."
    if isinstance(error, socket.gaierror):
        return "The hostname could not be found. Check the address and your connection."
    return str(error) or type(error).__name__
