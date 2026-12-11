"""Bounded, ordered SFTP batches on one worker-owned Paramiko channel."""

from paramiko import SFTPAttributes, SFTPError
from paramiko.sftp import (
    CMD_ATTRS,
    CMD_CLOSE,
    CMD_DATA,
    CMD_HANDLE,
    CMD_LSTAT,
    CMD_NAME,
    CMD_OPENDIR,
    CMD_READ,
    CMD_READDIR,
    CMD_STATUS,
    CMD_WRITE,
    int64,
)

BLOCK = 32 * 1024
WINDOW = 32 * BLOCK


class _Requests:
    # Paramiko has no public API for pipelining LSTAT. Its async receiver
    # interface routes replies by request ID, including replies consumed
    # while an intervening synchronous operation (e.g. CLOSE) is waiting.
    limit = WINDOW // BLOCK

    def __init__(self, sftp, opcode, arguments):
        if len(arguments) > self.limit:
            raise ValueError("Too many requests in one batch")
        self.sftp = sftp
        self.replies = {}
        self.ids = [sftp._async_request(self, opcode, *args) for args in arguments]

    def _async_response(self, opcode, message, request_id):
        self.replies[request_id] = (opcode, message)

    def ordered(self):
        while len(self.replies) < len(self.ids):
            self.sftp._read_response()
        for request_id in self.ids:
            yield self.replies[request_id]


class StatRequests(_Requests):
    limit = 16

    def __init__(self, sftp, paths):
        super().__init__(sftp, CMD_LSTAT, [(sftp._adjust_cwd(path),) for path in paths])

    def results(self):
        for opcode, message in self.ordered():
            if opcode == CMD_ATTRS:
                yield SFTPAttributes._from_msg(message)
            elif opcode == CMD_STATUS:
                try:
                    self.sftp._convert_status(message)
                except FileNotFoundError:
                    yield None
                else:
                    raise SFTPError("LSTAT returned success without attributes")
            else:
                raise SFTPError("Unexpected response to LSTAT")


def directory_entries(sftp, path):
    """Drain every reply in a window even when the server sends EOF first."""
    opcode, message = sftp._request(CMD_OPENDIR, sftp._adjust_cwd(path))
    if opcode != CMD_HANDLE:
        raise SFTPError("Expected a directory handle.")
    handle = message.get_binary()
    try:
        exhausted = False
        while not exhausted:
            requests = _Requests(sftp, CMD_READDIR, [(handle,)] * 4)
            for opcode, message in requests.ordered():
                if opcode == CMD_STATUS:
                    try:
                        sftp._convert_status(message)
                    except EOFError:
                        exhausted = True
                        continue
                if opcode != CMD_NAME:
                    raise SFTPError("Unexpected response to READDIR.")
                count = message.get_int()
                if count == 0:
                    raise SFTPError("Empty directory response without EOF.")
                for _ in range(count):
                    name, details = message.get_text(), message.get_text()
                    entry = SFTPAttributes._from_msg(message, name, details)
                    if name not in (".", ".."):
                        yield entry
    finally:
        if not sftp.get_channel().closed:
            sftp._request(CMD_CLOSE, handle)


def read_window(reader, start, end):
    """Pipeline up to 1 MiB on the queue worker without a prefetch thread."""
    sftp = reader.sftp
    spans = [
        (reader.handle, int64(pos), min(BLOCK, end - pos))
        for pos in range(start, end, BLOCK)
    ]
    requests = _Requests(sftp, CMD_READ, spans)
    for (_, pos, length), (opcode, msg) in zip(spans, requests.ordered(), strict=True):
        if opcode == CMD_STATUS:
            try:
                sftp._convert_status(msg)
            except EOFError as exc:
                raise OSError("Source changed during the transfer.") from exc
        if opcode != CMD_DATA:
            raise SFTPError("Expected file data.")
        block = msg.get_binary()
        if not block or len(block) > length:
            raise SFTPError("Invalid file data length.")
        if len(block) < length:
            # A server can legitimately cap the size of its replies.
            reader.seek(pos + len(block))
            block += reader.read(length - len(block))
        yield block


def write_window(writer, start, data):
    """Require a successful acknowledgement for every block before reporting it."""
    sftp = writer.sftp
    chunks = [
        (writer.handle, int64(start + offset), data[offset : offset + BLOCK])
        for offset in range(0, len(data), BLOCK)
    ]
    requests = _Requests(sftp, CMD_WRITE, chunks)
    for opcode, msg in requests.ordered():
        if opcode != CMD_STATUS:
            raise SFTPError("Expected a write acknowledgement.")
        sftp._convert_status(msg)
