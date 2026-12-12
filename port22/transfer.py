"""Stream a disk-backed directory walk into a bounded pool of SFTP copies."""

import concurrent.futures as futures
import contextlib
import errno
import ntpath
import os
import posixpath
import re
import socket
import stat
import threading
import time
from collections import OrderedDict

import paramiko
from conflicts import KEEP_BOTH, Paused, check, copy_name, should_replace
from connection import describe
from sftp_requests import (
    WINDOW,
    StatRequests,
    directory_entries,
    read_window,
    write_window,
)


def safe_name(name):
    if not name or name in (".", "..") or "/" in name or "\0" in name:
        raise ValueError("A directory contains an invalid filename.")
    return name


_WINDOWS_DEVICE = re.compile(
    r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9¹²³]|LPT[0-9¹²³])", re.I
)
_WINDOWS_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def windows_name(name):
    """Validate one component before *any* local path operation."""
    safe_name(name)
    if (
        _WINDOWS_INVALID.search(name)
        or name.endswith((" ", "."))
        or _WINDOWS_DEVICE.fullmatch(name.partition(".")[0].rstrip(" "))
        or len(name.encode("utf-16-le")) > 510
    ):
        raise ValueError(
            f"Windows cannot use {name!r} as a filename. Rename it on the server."
        )
    return name


def kind(info):
    # Junctions may look like directories even to lstat(). Reject all Windows
    # name-surrogate tags, but allow ordinary OneDrive placeholder data.
    if getattr(info, "st_reparse_tag", 0) & 0x20000000:
        return "link"
    mode = info.st_mode or 0
    if stat.S_ISDIR(mode):
        return "folder"
    if stat.S_ISREG(mode):
        return "file"
    return "link" if stat.S_ISLNK(mode) else "special"


def install_exclusive(temp, dest):
    """Publish without clobbering a file created after the initial check."""
    if os.name == "nt":
        # On Windows rename fails if the target exists. replace is opt-in.
        os.rename(temp, dest)
    else:
        os.link(temp, dest)
        os.unlink(temp)


def remove_interrupted(dst, temp, stop):
    # A previous process may have exited before the server closed its handle.
    # Windows servers translate the resulting sharing violation to EACCES.
    for delay in (0.05, 0.1, 0.2, 0.4, 0.8, None):
        check(stop)
        try:
            dst.remove(temp)
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if delay is None:
                raise
            stop.wait(delay)


# All open tabs share this registry. Only identical destinations contend, and
# the condition itself is never held during I/O or a conflict prompt.
_destinations = set()
_available = threading.Condition()


def _destination_key(path, profile):
    if profile is None:
        return ("local", ntpath.normpath(path).upper())
    return (
        profile["host"].casefold().rstrip("."),
        int(profile["port"]),
        posixpath.normpath(path),
    )


class Endpoint:
    def __init__(self, sftp=None, profile=None):
        self.sftp = sftp
        self.profile = profile
        self.path = posixpath if sftp else os.path

    @contextlib.contextmanager
    def reserve(self, path, stop, *, wait=True):
        key = _destination_key(path, self.profile)
        with _available:
            while key in _destinations and wait:
                check(stop)
                _available.wait(0.15)
            check(stop)
            acquired = key not in _destinations
            if acquired:
                _destinations.add(key)
        try:
            yield acquired
        finally:
            if acquired:
                with _available:
                    _destinations.remove(key)
                    _available.notify_all()

    def paths(self, root, rel):
        # Relative queue paths use "/" in both directions. A backslash or
        # drive prefix in a remote filename must never change the local path.
        validate = safe_name if self.sftp else windows_name
        paths = [root]
        for name in rel.split("/"):
            paths.append(self.path.join(paths[-1], validate(name)))
        return paths

    def stat(self, path):
        return self.sftp.lstat(path) if self.sftp else os.lstat(path)

    def existing(self, path):
        try:
            return self.stat(path)
        except FileNotFoundError:
            return None

    def list(self, path):
        if self.sftp:
            for entry in directory_entries(self.sftp, path):
                yield (
                    safe_name(entry.filename),
                    kind(entry),
                    entry.st_size or 0,
                    entry.st_mtime or 0,
                )
        else:
            with os.scandir(path) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    yield (
                        safe_name(entry.name),
                        kind(info),
                        info.st_size,
                        info.st_mtime,
                    )

    def stat_paths(self, paths):
        if not self.sftp:
            yield from map(self.existing, paths)
            return
        for start in range(0, len(paths), StatRequests.limit):
            group = paths[start : start + StatRequests.limit]
            yield from StatRequests(self.sftp, group).results()

    def inspect_path(self, root, rel):
        paths = self.paths(root, rel)
        # Verify every ancestor before the caller opens, lists or modifies a file.
        attrs = self.stat_paths(paths)
        for path in paths[:-1]:
            info = next(attrs)
            if info is None or kind(info) != "folder":
                raise ValueError(
                    f"Directory is missing, changed type or became a link: {path}"
                )
        return next(attrs)

    def open(self, path, mode):
        return self.sftp.open(path, mode) if self.sftp else open(path, mode)

    def remove(self, path):
        (self.sftp.remove if self.sftp else os.unlink)(path)

    def commit(self, temp, dest, replace):
        if self.sftp:
            (self.sftp.posix_rename if replace else self.sftp.rename)(temp, dest)
        elif replace:
            os.replace(temp, dest)
        else:
            install_exclusive(temp, dest)


def publish_copy(dst, temp, destination, stop):
    """Try numbered names using only no-overwrite rename, including after a race."""
    folder, name = dst.path.split(destination)
    for number in range(2, 1002):
        check(stop)
        candidate = copy_name(name, number)
        if not dst.sftp:
            windows_name(candidate)
        path = dst.path.join(folder, candidate)
        # Never wait on a second reservation. Another tab may be writing this
        # numbered name directly before it appears in the directory listing.
        with dst.reserve(path, stop, wait=False) as free:
            if not free or dst.existing(path) is not None:
                continue
            check(stop)
            try:
                dst.commit(temp, path, False)
                return
            except OSError:
                # SFTP servers often report an existing name as a generic failure.
                if dst.existing(temp) is None or dst.existing(path) is None:
                    raise
    raise FileExistsError("No free numbered name found. Rename the file and retry.")


def copy_file(
    src, dst, source, destination, item, job, stop, progress, decide, before, existing
):
    if kind(before) != "file":
        raise ValueError("Source changed type while queued.")
    temp = dst.path.join(
        dst.path.dirname(destination), f".port22-{job['id']}-{item['id']}.part"
    )

    keep_both = False

    def approved(existing):
        nonlocal keep_both
        choice = decide(item["rel"], before, existing)
        if not choice:
            return False
        if kind(existing) != "file":
            raise ValueError("Only regular files can be overwritten.")
        keep_both = choice is KEEP_BOTH
        return True

    if existing and not approved(existing):
        return "skipped"
    # The random batch ID plus persistent row ID identifies our interrupted staging file.
    interrupted = dst.existing(temp)
    if interrupted and kind(interrupted) != "file":
        raise ValueError("The temporary path is no longer a regular file.")
    if interrupted:
        remove_interrupted(dst, temp, stop)
    size = before.st_size
    progress(0, size)
    staged_by_us = committed = False
    try:
        with (
            src.open(source, "rb") as reader,
            dst.open(temp, "wx" if dst.sftp else "xb") as writer,
        ):
            staged_by_us = True
            if dst.sftp:
                dst.sftp.chmod(temp, 0o600)
            offset = 0
            while offset < size:
                check(stop)
                stop_at = min(size, offset + WINDOW)
                if src.sftp:
                    blocks = read_window(reader, offset, stop_at)
                else:
                    blocks = (reader.read(stop_at - offset),)
                for block in blocks:
                    if not block:
                        raise OSError("Source ended early.")
                    if dst.sftp:
                        write_window(writer, offset, block)
                    else:
                        writer.write(block)
                    offset += len(block)
                if offset != stop_at:
                    raise OSError("Source length changed during the transfer.")
                progress(offset, size)
            if not dst.sftp:
                writer.flush()
                try:
                    os.fsync(writer.fileno())
                except OSError as error:
                    if error.errno not in (errno.EINVAL, errno.EOPNOTSUPP):
                        raise
            # All bytes have been read. Overlap the final source check with closing
            # its remote handle, then verify the reply before publishing anything.
            final_stat = StatRequests(src.sftp, [source]) if src.sftp else None
        after = next(final_stat.results()) if final_stat else src.stat(source)
        if (
            after is None
            or kind(after) != "file"
            or (after.st_size, after.st_mtime) != (size, before.st_mtime)
        ):
            raise OSError(
                "Source changed during the transfer. Retry when it has finished changing."
            )
        # A file may appear or change while the staged copy is in progress.
        staged, target = dst.stat_paths([temp, destination])
        if staged is None or kind(staged) != "file" or staged.st_size != size:
            raise OSError("Destination size check failed.")
        check(stop)

        def identity(info):
            if info is not None:
                return kind(info), info.st_mode, info.st_size, info.st_mtime

        if not keep_both and target and identity(target) != identity(existing):
            if not approved(target):
                return "skipped"

        def apply_metadata(target):
            if dst.sftp:
                # Windows synthesises POSIX mode bits from the file extension
                # and read-only flag. Preserve existing server permissions.
                mode = stat.S_IMODE(target.st_mode) & 0o777 if target else 0o644
                dst.sftp.chmod(temp, mode)
                if before.st_mtime is not None:
                    dst.sftp.utime(temp, (int(before.st_mtime),) * 2)
            elif before.st_mtime is not None:
                # chmod on Windows can make a download permanently read-only.
                os.utime(temp, (before.st_mtime,) * 2)

        if not keep_both:
            apply_metadata(target)
            check(stop)
            try:
                dst.commit(temp, destination, bool(target))
            except OSError:
                if target:
                    raise
                target = dst.existing(destination)
                if not target:
                    raise
                if not approved(target):
                    return "skipped"
                if not keep_both:
                    apply_metadata(target)
                    check(stop)
                    dst.commit(temp, destination, True)
        if keep_both:
            apply_metadata(None)
            publish_copy(dst, temp, destination, stop)
        committed = True
        return "done"
    finally:
        if staged_by_us and not committed:
            with contextlib.suppress(Exception):
                dst.remove(temp)


class NoSpareChannel(Exception):
    """The server declined an extra worker. Its item goes back to the shared queue."""


class Batch:
    scan_limit = 5

    def __init__(self, store, session, job, limit, conflicts=None):
        self.store, self.session, self.job = store, session, job
        self.limit = max(1, min(20, limit))
        self.stop = threading.Event()
        self.lock = threading.Lock()
        # Share one SSH transport between scanners and file workers. At the
        # default eight files, keep room to browse on a ten-channel server.
        self.worker_count = max(self.limit, min(9, self.limit + self.scan_limit))
        self.schedule = threading.Condition()
        self.scanning = self.copying = 0
        self._folders = {}
        self.active = {}
        self.recent = OrderedDict()
        self.conflicts = conflicts
        self.transferred = 0
        self.finished_at = None
        self.outcome = None
        self.local = threading.local()
        self.channel_lock = threading.Lock()
        self.idle_channels = []
        self.channel_count = 0
        self.channel_limit = self.worker_count
        self.thread = threading.Thread(
            target=self.run, daemon=True, name="queue-controller"
        )

    def snapshot(self):
        with self.lock:
            return dict(self.active), self.transferred

    def activity(self):
        with self.lock:
            return self.recent.copy()

    def scanning_folder(self):
        with self.lock:
            return next(reversed(self._folders.values()), None)

    def decide(self, path, source, target):
        if self.conflicts:
            return self.conflicts.resolve(self, path, source, target)
        return should_replace(self.job["policy"], source, target)

    def channel(self):
        with self.channel_lock:
            while self.idle_channels:
                channel = self.idle_channels.pop()
                if not channel.get_channel().closed:
                    break
                self.channel_count -= 1
            else:
                if self.channel_count >= self.channel_limit:
                    raise NoSpareChannel()
                try:
                    channel = self.session.channel()
                except paramiko.ChannelException:
                    if self.channel_count:
                        self.channel_limit = self.channel_count
                        raise NoSpareChannel()
                    raise
                self.channel_count += 1
            self.local.sftp = channel
            return channel

    def release_channel(self, *, discard=False):
        channel = getattr(self.local, "sftp", None)
        if channel is None:
            return
        if discard:
            with contextlib.suppress(Exception):
                channel.close()
        with self.channel_lock:
            if discard or channel.get_channel().closed:
                self.channel_count -= 1
            else:
                self.idle_channels.append(channel)
        self.local.sftp = None

    def discover(self, source, srcpath, rel):
        rows = []
        seen_folder = seen_file = False
        last_flush = time.monotonic()

        def flush():
            accepted = self.store.discovered(self.job["id"], rel, rows)
            if accepted and rows:
                with self.schedule:
                    self.schedule.notify_all()
            rows.clear()
            return accepted

        for name, typ, size, _ in source.list(srcpath):
            check(self.stop)
            rows.append((posixpath.join(rel, name), typ, size))
            first = (typ == "folder" and not seen_folder) or (
                typ == "file" and not seen_file
            )
            seen_folder |= typ == "folder"
            seen_file |= typ == "file"
            now = time.monotonic()
            if first or len(rows) >= 128 or now - last_flush >= 0.1:
                if not flush():
                    return "removed"
                last_flush = now
        return "done" if flush() else "removed"

    def execute(self, item):
        check(self.stop)
        if item["kind"] in ("link", "special"):
            return "skipped"
        rel = item["rel"]
        local = Endpoint()
        # Fail only the incompatible entry, before requesting a worker channel.
        download = self.job["direction"] == "Download"
        local_root = self.job["dst" if download else "src"]
        local_path = local.paths(local_root, rel)[-1]
        if download:
            collision = self.store.download_collision(item)
            if collision:
                raise ValueError(
                    f"Windows treats this name as {collision!r}. Rename one on the server."
                )
        remote = Endpoint(self.channel(), self.session.profile)
        if download:
            source, dest = remote, local
            srcpath, dstpath = posixpath.join(self.job["src"], rel), local_path
        else:
            source, dest = local, remote
            srcpath, dstpath = local_path, posixpath.join(self.job["dst"], rel)
        # Recheck both paths after any earlier tab has finished its copy.
        # Reserve folder creation only, so separate trees can merge in parallel.
        with dest.reserve(dstpath, self.stop):
            info = source.inspect_path(self.job["src"], rel)
            if info is None:
                raise FileNotFoundError(
                    errno.ENOENT, os.strerror(errno.ENOENT), srcpath
                )
            target = dest.inspect_path(self.job["dst"], rel)
            if item["kind"] != "folder":
                return self.copy(item, source, dest, srcpath, dstpath, info, target)
            if kind(info) != "folder":
                raise ValueError("The selected folder changed type.")
            if target is None:
                (dest.sftp.mkdir if dest.sftp else os.mkdir)(dstpath)
            elif kind(target) != "folder":
                if not self.decide(rel, info, target):
                    return "skipped"
                raise ValueError("A folder cannot replace a file or symbolic link.")
        return self.discover(source, srcpath, rel)

    def copy(self, item, source, dest, srcpath, dstpath, info, target):
        rel = item["rel"]
        previous = 0

        def progress(offset, size):
            nonlocal previous
            if size != item["size"]:
                with self.store.write() as db:
                    db.execute(
                        "UPDATE entries SET size=? WHERE id=?", (size, item["id"])
                    )
                item["size"] = size
            with self.lock:
                self.recent[item["id"]] = (rel, offset, size, "working")
                self.active[item["id"]] = (rel, offset, size)
                self.transferred += offset - previous
            previous = offset

        return copy_file(
            source,
            dest,
            srcpath,
            dstpath,
            item,
            self.job,
            self.stop,
            progress,
            self.decide,
            info,
            target,
        )

    def work(self, item):
        state = "stopped"
        message, bump = "", 0
        if item["kind"] == "folder":
            with self.lock:
                self._folders[item["id"]] = item["rel"]
        if item["kind"] == "file":
            with self.lock:
                self.recent.pop(item["id"], None)
                if len(self.recent) >= 256:
                    oldest = next(
                        (k for k, row in self.recent.items() if row[3] != "working"),
                        None,
                    )
                    if oldest is not None:
                        del self.recent[oldest]
                self.recent[item["id"]] = (item["rel"], 0, item["size"], "working")
        try:
            state = self.execute(item)
        except Paused:
            state = "paused"
        except NoSpareChannel:
            state = "waiting"
            raise
        except Exception as error:
            state = "failed"
            self.release_channel(discard=True)
            network = (
                isinstance(
                    error,
                    (
                        EOFError,
                        ConnectionError,
                        socket.timeout,
                        socket.gaierror,
                        paramiko.SSHException,
                        paramiko.ssh_exception.NoValidConnectionsError,
                    ),
                )
                or getattr(error, "errno", None)
                in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EPIPE)
                or str(error).lower()
                in ("socket is closed", "server connection dropped", "channel closed.")
            )
            retry = network and not isinstance(
                error, (paramiko.BadHostKeyException, paramiko.AuthenticationException)
            )
            if self.stop.is_set():
                state = "paused"
            elif retry and item["tries"] < 2:
                state = "retry"
                self.stop.wait(2 * (item["tries"] + 1))
                message, bump = describe(error), 1
            else:
                if network:
                    self.stop.set()
                message = describe(error)
        finally:
            self.release_channel()
            with self.lock:
                self._folders.pop(item["id"], None)
                self.active.pop(item["id"], None)
                if item["id"] in self.recent:
                    name, offset, size, _ = self.recent[item["id"]]
                    self.recent[item["id"]] = (name, offset, size, state)
            # A worker may immediately reclaim a retry. Never let this attempt
            # clear the next attempt's live activity after publishing "ready".
            if state != "stopped":
                result = "ready" if state in ("paused", "waiting", "retry") else state
                self.store.finish(item["id"], result, message, bump)

    def worker(self):
        job = self.job["id"]
        while True:
            with self.schedule:
                while not self.stop.is_set():
                    if self.copying < self.limit:
                        item = self.store.take(job, folders=False)
                        if item:
                            self.copying += 1
                            break
                    scan_slots = min(self.scan_limit, max(1, self.worker_count - 1))
                    if self.scanning < scan_slots:
                        item = self.store.take(job, folders=True)
                        if item:
                            self.scanning += 1
                            break
                    if not (self.copying or self.scanning):
                        return
                    self.schedule.wait()
                else:
                    return
            try:
                self.work(item)
            except NoSpareChannel:
                # Keep a copy slot available when a server accepts fewer channels.
                with self.schedule:
                    self.worker_count -= 1
                return
            finally:
                with self.schedule:
                    if item["kind"] == "folder":
                        self.scanning -= 1
                    else:
                        self.copying -= 1
                    self.schedule.notify_all()

    def run(self):
        job = self.job["id"]
        self.store.status(job, "Running")
        problem = False
        try:
            workers = self.worker_count
            with futures.ThreadPoolExecutor(
                max_workers=workers, thread_name_prefix="sftp"
            ) as pool:
                tasks = [pool.submit(self.worker) for _ in range(workers)]
                for task in futures.as_completed(tasks):
                    task.result()
        except Exception as error:
            problem = True
            with self.store.write() as db:
                db.execute(
                    "UPDATE entries SET state='failed',error=? WHERE job=? AND state IN ('working','ready')",
                    (describe(error), job),
                )
        finally:
            for channel in self.idle_channels:
                with contextlib.suppress(Exception):
                    channel.close()
            states = {r["state"] for r in self.store.states(job)}
            status = (
                "Paused"
                if "ready" in states
                else "Needs attention"
                if problem or "failed" in states
                else "Complete"
            )
            self.store.status(job, status)
            self.outcome = status
            self.finished_at = time.monotonic()

    def pause(self):
        self.stop.set()
        with _available:
            _available.notify_all()
        with self.schedule:
            self.schedule.notify_all()
