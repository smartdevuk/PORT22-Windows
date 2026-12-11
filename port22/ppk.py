"""Read PuTTY v2/v3 SSH identities in memory. PuTTY manual, Appendix C.

https://www.puttyssh.org/0.83/htmldoc/AppendixC.html
"""

import base64
import binascii
import hashlib
import hmac
from io import BytesIO

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.argon2 import Argon2d, Argon2i, Argon2id

_KDFS = {b"Argon2d": Argon2d, b"Argon2i": Argon2i, b"Argon2id": Argon2id}
_ALGORITHMS = {
    b"ssh-rsa",
    b"ssh-ed25519",
    b"ecdsa-sha2-nistp256",
    b"ecdsa-sha2-nistp384",
    b"ecdsa-sha2-nistp521",
}
_INVALID = "This PuTTY key is incomplete or damaged. Select the original .ppk file."


class _Fields:
    def __init__(self, data):
        # Preserve the raw bytes of comments, including trailing spaces.
        self.lines = iter(data.rstrip(b"\r\n").splitlines())

    def field(self, label):
        line = next(self.lines, b"")
        prefix = label + b": "
        if not line.startswith(prefix):
            raise ValueError(_INVALID)
        return line[len(prefix) :]

    def number(self, label):
        value = self.field(label)
        if not value.isdigit() or len(value) > 9 or int(value) < 1:
            raise ValueError(_INVALID)
        return int(value)

    def hex_value(self, label):
        try:
            return binascii.unhexlify(self.field(label))
        except binascii.Error:
            raise ValueError(_INVALID) from None

    def blob(self, label):
        count = self.number(label)
        if count > 4096:
            raise ValueError(_INVALID)
        try:
            data = base64.b64decode(
                b"".join(next(self.lines, b"") for _ in range(count)), validate=True
            )
        except binascii.Error:
            raise ValueError(_INVALID) from None
        if not data or len(data) > 16384:
            raise ValueError(_INVALID)
        return data

    def kdf(self):
        variant = _KDFS.get(self.field(b"Key-Derivation"))
        if not variant:
            raise ValueError("Unsupported PuTTY key derivation method.")
        memory = self.number(b"Argon2-Memory")
        passes = self.number(b"Argon2-Passes")
        lanes = self.number(b"Argon2-Parallelism")
        salt = self.hex_value(b"Argon2-Salt")
        if memory < 8 * lanes or not 8 <= len(salt) <= 1024:
            raise ValueError(_INVALID)
        # This header is read before authentication. Bound both allocation and work.
        if (
            lanes > 64
            or memory > 256 * 1024
            or passes > 10000
            or memory * passes > 4194304
        ):
            raise ValueError(
                "The PuTTY key's Argon2 settings exceed the supported resource limits."
            )
        return variant(
            salt=salt, length=80, iterations=passes, lanes=lanes, memory_cost=memory
        )


def _legacy_keys(password):
    # PuTTY v2 specifies SHA-1 and a zero IV. Never use this when creating new keys.
    block = b"".join(
        hashlib.sha1(n.to_bytes(4, "big") + password).digest() for n in (0, 1)
    )
    mac_key = hashlib.sha1(b"putty-private-key-file-mac-key" + password).digest()
    return block[:32], bytes(16), mac_key


def _identity(algorithm, public, private, encrypted):
    advertised = algorithm + b" " + base64.b64encode(public)
    pub = serialization.load_ssh_public_key(advertised)
    stream = BytesIO(private)

    def field():
        prefix = stream.read(4)
        length = int.from_bytes(prefix, "big")
        if len(prefix) != 4 or length > 2049 or not length:
            raise ValueError(_INVALID)
        data = stream.read(length)
        if len(data) != length:
            raise ValueError(_INVALID)
        return data

    def positive():
        n = int.from_bytes(field(), "big", signed=True)
        if n < 1:
            raise ValueError(_INVALID)
        return n

    if isinstance(pub, ed25519.Ed25519PublicKey):
        # PuTTY stores the fixed-length Ed25519 seed in an SSH string.
        key = ed25519.Ed25519PrivateKey.from_private_bytes(field())
    elif isinstance(pub, ec.EllipticCurvePublicKey):
        key = ec.derive_private_key(positive(), pub.curve)
    elif isinstance(pub, rsa.RSAPublicKey):
        if pub.key_size > 16384:
            raise ValueError(_INVALID)
        d, p, q, inverse = (positive() for _ in range(4))
        if min(p, q) < 2:
            raise ValueError(_INVALID)
        key = rsa.RSAPrivateNumbers(
            p,
            q,
            d,
            rsa.rsa_crt_dmp1(d, p),
            rsa.rsa_crt_dmq1(d, q),
            inverse,
            pub.public_numbers(),
        ).private_key()
    else:
        raise ValueError(_INVALID)
    # PuTTY appends random bytes only to fill the final encrypted AES block.
    if len(stream.read()) > (15 if encrypted else 0):
        raise ValueError(_INVALID)
    actual = key.public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
    )
    if not hmac.compare_digest(actual, advertised):
        raise ValueError(_INVALID)
    return key


def load_ppk(raw, ask_secret):
    """Return a validated cryptography key without writing a converted key to disk."""
    fields = _Fields(raw)
    if raw.startswith(b"PuTTY-User-Key-File-3:"):
        algorithm = fields.field(b"PuTTY-User-Key-File-3")
        legacy = False
    elif raw.startswith(b"PuTTY-User-Key-File-2:"):
        algorithm = fields.field(b"PuTTY-User-Key-File-2")
        legacy = True
    else:
        raise ValueError("Choose a PuTTY key saved in PPK version 2 or 3.")
    if algorithm not in _ALGORITHMS:
        raise ValueError("Choose an Ed25519, RSA or ECDSA PuTTY key.")
    cipher = fields.field(b"Encryption")
    if cipher not in (b"none", b"aes256-cbc"):
        raise ValueError("Unsupported PuTTY key encryption.")
    encrypted = cipher != b"none"
    comment = fields.field(b"Comment")
    public = fields.blob(b"Public-Lines")
    kdf = fields.kdf() if encrypted and not legacy else None
    private = fields.blob(b"Private-Lines")
    expected = fields.hex_value(b"Private-MAC")
    if (
        len(expected) != (20 if legacy else 32)
        or next(fields.lines, None) is not None
        or (encrypted and len(private) % 16)
    ):
        raise ValueError(_INVALID)

    password = ask_secret().encode("utf-8") if encrypted else b""
    if legacy:
        key, iv, mac_key = _legacy_keys(password)
    elif encrypted:
        material = kdf.derive(password)
        key, iv, mac_key = material[:32], material[32:48], material[48:]
    else:
        mac_key = b""
    if encrypted:
        decryptor = Cipher(algorithms.AES256(key), modes.CBC(iv)).decryptor()
        private = decryptor.update(private) + decryptor.finalize()

    # Verify the authenticated fields, including any padding, before parsing secrets.
    mac = hmac.new(mac_key, digestmod="sha1" if legacy else "sha256")
    for part in (algorithm, cipher, comment, public, private):
        mac.update(len(part).to_bytes(4, "big"))
        mac.update(part)
    if not hmac.compare_digest(mac.digest(), expected):
        if encrypted:
            raise ValueError(
                "Could not unlock the PuTTY key. Check the passphrase and key file."
            )
        raise ValueError(
            "The PuTTY key failed its integrity check. Select the original .ppk file."
        )
    try:
        return _identity(algorithm, public, private, encrypted)
    except (ValueError, TypeError, OverflowError, UnsupportedAlgorithm):
        raise ValueError(_INVALID) from None
