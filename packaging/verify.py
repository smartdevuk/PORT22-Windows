"""Check local build outputs without installing. Pass the path to 7z.exe if needed."""

import os
import shutil
import subprocess
import sys
import time
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile


def sha256(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def check_startup(exe, data_dir):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PORT22_DATA_DIR=str(data_dir))
    options = dict(
        cwd=data_dir.parent, env=env, creationflags=subprocess.CREATE_NO_WINDOW
    )
    process = subprocess.Popen([exe], **options)
    try:
        for _ in range(150):
            if process.poll() is not None:
                raise RuntimeError(f"Unexpected exit code {process.returncode}")
            if (data_dir / "relay.db").is_file():
                break
            time.sleep(0.1)
        else:
            raise TimeoutError("Application did not initialise its database.")
        subprocess.run([exe], **options, check=True, timeout=15)
        for _ in range(50):
            if process.poll() is not None:
                raise RuntimeError("Primary instance exited.")
            if not (data_dir / "activate").exists():
                print("Offscreen launch and single-instance activation passed.")
                return
            time.sleep(0.1)
        raise TimeoutError("Application did not process the second launch.")
    finally:
        process.terminate()
        process.wait(timeout=10)


def verify(target, seven_zip):
    dist = Path("dist")
    packages = {}
    for line in (dist / "SHA256SUMS.txt").read_text("ascii").splitlines():
        expected, name = line.split("  ")
        path = dist / name
        if sha256(path) != expected:
            raise ValueError(f"Checksum mismatch for {path}")
        packages[path.suffix] = path
    # Extract the setup payload only. Never run the installer or the uninstaller.
    subprocess.run([seven_zip, "x", "-y", f"-o{target}", packages[".exe"]], check=True)
    with ZipFile(packages[".zip"]) as archive:
        for member in archive.namelist():
            path = target / Path(member).relative_to("PORT22")
            if path.read_bytes() != archive.read(member):
                raise ValueError(f"Installer and ZIP differ for {member}")
        print(
            f"Verified both package hashes and {len(archive.namelist())} matching files."
        )
    check_startup(target / "PORT22.exe", target / "test-profile")


if __name__ == "__main__":
    default = Path(os.environ["ProgramFiles"]) / "7-Zip" / "7z.exe"
    tool = sys.argv[1] if len(sys.argv) > 1 else shutil.which("7z") or default
    with TemporaryDirectory(prefix="PORT22 test ") as directory:
        verify(Path(directory), tool)
