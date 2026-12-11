"""Exercise GitHub release selection and installer downloads without a network."""

import hashlib
import sys
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "port22"))
import updates

RELEASES = "https://github.com/smartdevuk/PORT22-Windows/releases"
PAYLOAD = b"test installer bytes" * 65536
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


def release(version="1.0.2"):
    name = f"PORT22-{version}-windows-x64-setup.exe"
    return {
        "tag_name": f"v{version}",
        "draft": False,
        "prerelease": False,
        "assets": [
            {"name": "SHA256SUMS.txt"},
            {
                "name": name,
                "state": "uploaded",
                "browser_download_url": f"{RELEASES}/download/v{version}/{name}",
                "size": len(PAYLOAD),
                "digest": f"sha256:{DIGEST}",
            },
        ],
    }


class ReleaseTests(unittest.TestCase):
    def test_numeric_versions_never_offer_a_downgrade(self):
        for latest in ("1.0.9", "1.0.10", "0.99.99"):
            self.assertIsNone(updates.parse_release(release(latest), "1.0.10"))
        for latest in ("1.0.11", "1.10.0", "2.0.0"):
            self.assertEqual(
                updates.parse_release(release(latest), "1.0.10").version, latest
            )

    def test_only_published_stable_tags(self):
        data = release()
        for key in data:
            missing = data.copy()
            del missing[key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                updates.parse_release(missing, "1.0.1")
        for change in (
            {"draft": True},
            {"prerelease": True},
            {"assets": {}},
            {"tag_name": "1.0.2"},
            {"tag_name": "v1.1"},
            {"tag_name": "v1.0.2-beta"},
            {"tag_name": "v1.0.2/other"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                updates.parse_release(data | change, "1.0.1")

    def test_only_official_links(self):
        data = release()
        data["html_url"] = "https://example.invalid/"
        result = updates.parse_release(data, "1.0.1")
        self.assertEqual(result.url, f"{RELEASES}/tag/v1.0.2")
        asset = result.installer
        self.assertEqual(asset.name, "PORT22-1.0.2-windows-x64-setup.exe")
        self.assertEqual(asset.url, f"{RELEASES}/download/v1.0.2/{asset.name}")
        self.assertEqual(asset.sha256, DIGEST)
        self.assertEqual(asset.size, len(PAYLOAD))

    def test_new_version_without_a_trusted_installer(self):
        data = release()
        asset = data["assets"][1]
        url = asset["browser_download_url"]
        for change in (
            {"name": "../setup.exe"},
            {"state": "starter"},
            {"browser_download_url": url.replace("https:", "http:")},
            {"browser_download_url": url.replace("smartdevuk", "someone")},
            {"browser_download_url": url.replace("v1.0.2", "v1.0.1")},
            {"digest": None},
            {"digest": f"sha1:{DIGEST}"},
            {"digest": "sha256:" + "g" * 64},
            {"size": 0},
            {"size": 256 * 1024 * 1024 + 1},
        ):
            with self.subTest(change=change):
                candidate = data | {"assets": [asset | change]}
                result = updates.parse_release(candidate, "1.0.1")
                self.assertEqual(result.version, "1.0.2")
                self.assertIsNone(result.installer)
        self.assertIsNone(
            updates.parse_release(data | {"assets": []}, "1.0.1").installer
        )


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.asset = updates.parse_release(release(), "1.0.1").installer
        self.cancelled = Event()
        self.progress = []
        self.request = self.enterContext(patch.object(updates, "_open"))

    def download(self, payload):
        self.request.return_value = BytesIO(payload)
        return updates.download_installer(
            self.asset, self.folder, self.progress.append, self.cancelled
        )

    def test_download_and_verify(self):
        path = self.download(PAYLOAD)
        self.request.assert_called_once_with(self.asset.url)
        self.assertEqual(path, self.folder / self.asset.name)
        self.assertEqual(path.read_bytes(), PAYLOAD)
        self.assertEqual(self.progress[-1], 100)
        self.assertEqual(self.progress, sorted(self.progress))

    def test_wrong_hash_and_wrong_length_leave_no_file(self):
        for payload in (b"x" + PAYLOAD[1:], PAYLOAD[:-1], PAYLOAD + b"x"):
            with self.subTest(size=len(payload)):
                with self.assertRaises(ValueError):
                    self.download(payload)
                self.assertEqual(list(self.folder.iterdir()), [])

    def test_cancelled_download_leaves_no_file(self):
        self.cancelled.set()
        with self.assertRaises(InterruptedError):
            self.download(PAYLOAD)
        self.assertEqual(list(self.folder.iterdir()), [])
