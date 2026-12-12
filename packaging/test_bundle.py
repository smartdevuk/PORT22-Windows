"""Run selected loopback cases using the modules frozen into the local build."""

import logging
import marshal
import sys
import unittest
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]


def main():
    # Only use with a trusted local build, just like running the executable.
    archive = CArchiveReader(str(ROOT / "dist" / "PORT22" / "PORT22.exe"))
    modules = archive.open_embedded_archive("PYZ.pyz")
    for name in (
        "ppk",
        "conflicts",
        "connection",
        "sftp_requests",
        "store",
        "transfer",
        "visual",
        "widgets",
        "dialogs",
        "telemetry",
        "updates",
        "preferences",
        "workspace",
        "app",
    ):
        spec = spec_from_loader(name, loader=None, origin="PORT22.exe")
        module = module_from_spec(spec)
        sys.modules[name] = module
        module.__file__ = str(ROOT / "dist" / "PORT22" / "_internal" / f"{name}.py")
        # PyInstaller stores the entry point in the outer archive.
        code = (
            marshal.loads(archive.extract(name))
            if name == "app"
            else modules.extract(name)
        )
        exec(code, vars(module))
    sys.path.insert(0, str(ROOT / "tests"))
    cases = unittest.defaultTestLoader.loadTestsFromNames(
        [
            "loopback_test.Transfers.test_round_trip",
            "loopback_test.Transfers.test_network_drop_during_upload",
            "loopback_test.Transfers.test_network_drop_during_download",
            "loopback_test.Trust",
            "ppk_test",
            "updates_test",
            "preferences_test",
            "tabs_test",
            "concurrency_test",
            "parallel_safety_test",
            "lanes_test",
            "details_test",
        ]
    )
    logging.getLogger("paramiko.transport").setLevel(logging.CRITICAL)
    return not unittest.TextTestRunner(verbosity=2).run(cases).wasSuccessful()


if __name__ == "__main__":
    sys.exit(main())
