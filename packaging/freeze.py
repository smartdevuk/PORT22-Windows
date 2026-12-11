"""Freeze the app, preserve source and notices, and create the portable archive."""

import platform
import shutil
import sys
from importlib.metadata import distribution
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import PyInstaller.__main__
from PyInstaller.building.icon import normalize_icon_type

BUILD = Path("build")
DIST = Path("dist")
BUNDLE = DIST / "PORT22"


def freeze(version):
    if (
        sys.platform != "win32"
        or platform.machine().upper() != "AMD64"
        or sys.maxsize < 2**32
    ):
        raise SystemExit("Use x64 Python on x64 Windows.")
    BUILD.mkdir(exist_ok=True)
    icon = normalize_icon_type("assets/port22.png", ("ico",), "ico", str(BUILD))
    shutil.copyfile(icon, BUILD / "port22.ico")
    number = tuple(map(int, version.split("."))) + (0,)
    info = BUILD / "version.txt"
    info.write_text(
        f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={number}, prodvers={number}, fileType=1),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'smartdevuk'),
      StringStruct('FileDescription', 'PORT22 SFTP client'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('InternalName', 'PORT22'),
      StringStruct('OriginalFilename', 'PORT22.exe'),
      StringStruct('ProductName', 'PORT22'),
      StringStruct('ProductVersion', '{version}'),
      StringStruct('LegalCopyright', 'Copyright 2026 smartdevuk')
    ])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ])""",
        encoding="utf-8",
    )
    PyInstaller.__main__.run(
        [
            "--noconfirm",
            "--clean",
            "--onedir",
            "--windowed",
            "--noupx",
            "--name",
            "PORT22",
            "--specpath",
            str(BUILD),
            "--paths",
            str(Path("port22").resolve()),
            "--icon",
            str((BUILD / "port22.ico").resolve()),
            "--version-file",
            str(info.resolve()),
            "--add-data",
            f"{Path('assets/port22.png').resolve()}:assets",
            "--exclude-module",
            "tkinter",
            "--exclude-module",
            "PIL",
            "port22/app.py",
        ]
    )


def include_sources():
    # Only application and build inputs belong here. Never archive the workspace.
    inputs = [
        "LICENSE",
        "assets/port22.png",
        "requirements.txt",
        "build.ps1",
        "packaging/freeze.py",
        "packaging/installer.nsi",
        "packaging/verify.py",
    ]
    with ZipFile(BUNDLE / "Source.zip", "w", ZIP_DEFLATED) as source:
        for name in inputs:
            source.write(name)
        for path in sorted(Path("port22").glob("*.py")):
            source.write(path)


def include_notices():
    licenses = BUNDLE / "Licenses"
    licenses.mkdir()
    shutil.copyfile("LICENSE", BUNDLE / "LICENSE.txt")
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", licenses / "Python.txt")
    shutil.copyfile(".tools/nsis-3.12/COPYING", licenses / "NSIS.txt")
    notices = [
        "PORT22 for Windows | https://github.com/smartdevuk/PORT22-Windows",
        "PORT22 source is licensed under MIT. See LICENSE.txt.",
        "The combined application includes PyQt5 under GNU GPL version 3.",
        "Qt is distributed under GNU LGPL version 3. Both texts are in the",
        "PyQt5-Qt5 licence file. PyQt5 is provided by Riverbank Computing Limited.",
        "PyQt5 source: https://pypi.org/project/PyQt5/#files",
        "Qt source: https://download.qt.io/archive/qt/5.15/5.15.2/single/",
        "Extract Source.zip to rebuild. Create an x64 Python virtual environment",
        "named .venv, install requirements.txt into it and run .\\build.ps1.",
        "",
        f"Python {platform.python_version()}",
        "NSIS 3.12 (installer)",
    ]
    for name in (
        "PyQt5",
        "PyQt5-Qt5",
        "PyQt5-sip",
        "paramiko",
        "bcrypt",
        "cffi",
        "cryptography",
        "invoke",
        "PyNaCl",
        "pycparser",
        "PyInstaller",
    ):
        dist = distribution(name)
        notices.append(
            f"{name} {dist.version}   https://pypi.org/project/{name}/{dist.version}/"
        )
        for entry in dist.files or ():
            if entry.name.upper().startswith(("LICENSE", "COPYING", "NOTICE")):
                filename = entry.name.removesuffix(".txt")
                shutil.copyfile(
                    dist.locate_file(entry), licenses / f"{name}-{filename}.txt"
                )
    (licenses / "About.txt").write_text("\n".join(notices) + "\n", encoding="utf-8")


def package(version):
    # Use the same file list for the ZIP and uninstaller. Preserve user-added files.
    remove = []
    output = DIST / f"PORT22-{version}-windows-x64-portable.zip"
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for path in sorted(BUNDLE.rglob("*")):
            target = str(path.relative_to(BUNDLE)).replace("$", "$$")
            if path.is_file():
                archive.write(path, path.relative_to(DIST))
                remove.append(f'Delete "$INSTDIR\\{target}"')
            elif path.is_dir():
                remove.append(f'RMDir "$INSTDIR\\{target}"')
    (BUILD / "remove.nsh").write_text(
        "\n".join(reversed(remove)) + "\n", encoding="utf-8-sig"
    )


if __name__ == "__main__":
    release = sys.argv[1]
    freeze(release)
    include_sources()
    include_notices()
    package(release)
