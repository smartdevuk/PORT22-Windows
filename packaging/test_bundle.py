"""Run selected loopback cases using the modules frozen into the local build."""

import logging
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
    for name in ("conflicts", "connection", "sftp_requests", "store", "transfer"):
        spec = spec_from_loader(name, loader=None, origin="PORT22.exe")
        module = module_from_spec(spec)
        sys.modules[name] = module
        exec(modules.extract(name), vars(module))
    sys.path.insert(0, str(ROOT / "tests"))
    cases = unittest.defaultTestLoader.loadTestsFromNames(
        [
            "loopback_test.Transfers.test_round_trip",
            "loopback_test.Transfers.test_network_drop_during_upload",
            "loopback_test.Transfers.test_network_drop_during_download",
            "loopback_test.Trust",
        ]
    )
    logging.getLogger("paramiko.transport").setLevel(logging.CRITICAL)
    return not unittest.TextTestRunner(verbosity=2).run(cases).wasSuccessful()


if __name__ == "__main__":
    sys.exit(main())
