# -*- coding: utf-8 -*-
"""Тесты проверки и установки обновлений через GitHub Releases."""
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from dataclasses import replace
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from core import updater
from core.version import APP_VERSION


class FakeResponse:
    def __init__(self, data):
        self.data = data
        self.status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        if size is None or size < 0:
            data, self.data = self.data, b""
            return data
        chunk = self.data[:size]
        self.data = self.data[size:]
        return chunk


class FakeOpener:
    def __init__(self, responses):
        self.responses = responses
        self.requests = []

    def __call__(self, request, timeout=None):
        url = request.full_url
        self.requests.append((url, dict(request.header_items()), timeout))
        response = self.responses[url]
        if isinstance(response, Exception):
            raise response
        data = response if isinstance(response, bytes) else json.dumps(response).encode("utf-8")
        return FakeResponse(data)


def make_release(tag, name=None, prerelease=False, draft=False, win64=True, digest=None,
                 checksum_asset=True, body="Изменения"):
    assets = []
    if win64:
        entry = {
            "name": f"FunPay-{tag.lstrip('v')}-win64.zip",
            "browser_download_url": f"https://github.com/Zukzer/repo/releases/download/{tag}/FunPay-{tag.lstrip('v')}-win64.zip",
            "size": 12345,
        }
        if digest:
            entry["digest"] = f"sha256:{digest}"
        assets.append(entry)
    if checksum_asset:
        assets.append({
            "name": "SHA256SUMS.txt",
            "browser_download_url": f"https://github.com/Zukzer/repo/releases/download/{tag}/SHA256SUMS.txt",
            "size": 185,
        })
    return {
        "tag_name": tag,
        "name": name or f"FunPay {tag.lstrip('v')}",
        "draft": draft,
        "prerelease": prerelease,
        "published_at": "2026-12-28T20:00:00Z",
        "html_url": f"https://github.com/Zukzer/repo/releases/tag/{tag}",
        "body": body,
        "assets": assets,
    }


class UpdaterTests(unittest.TestCase):
    def test_parse_version_and_repo(self):
        self.assertEqual(updater.parse_version("1.3 beta"), (1, 3, 0))
        self.assertEqual(updater.parse_version("v1.2-beta"), (1, 2, 0))
        self.assertEqual(updater.parse_version("1.2.10"), (1, 2, 10))
        self.assertIsNone(updater.parse_version("beta"))
        self.assertEqual(updater.normalize_github_repo("Zukzer/FunPay-1.2-beta-Windows"),
                         "Zukzer/FunPay-1.2-beta-Windows")
        self.assertEqual(updater.normalize_github_repo(
            "https://github.com/Zukzer/FunPay-1.2-beta-Windows/releases"), "Zukzer/FunPay-1.2-beta-Windows")
        self.assertEqual(updater.normalize_github_repo("git@github.com:Zukzer/repo.git"), "Zukzer/repo")
        self.assertEqual(updater.normalize_github_repo(""), "")
        for bad in ("", "https://example.com/user/repo", "onlyowner"):
            if bad == "":
                continue
            with self.assertRaises(ValueError, msg=bad):
                updater.normalize_github_repo(bad)

    def test_find_available_update_selects_latest_release(self):
        releases = [
            make_release("v1.1-beta"),
            make_release("v1.2-beta"),
            make_release("v1.3-beta", digest="a" * 64, body="Оптимизация и обновления"),
            make_release("v1.4-beta", draft=True),
            make_release("v1.5-beta", win64=False),
        ]
        info = updater.find_available_update(releases, current_version="1.2 beta")
        self.assertIsNotNone(info)
        self.assertEqual(info.version, "1.3-beta")
        self.assertEqual(info.version_key, (1, 3, 0))
        self.assertEqual(info.asset_name, "FunPay-1.3-beta-win64.zip")
        self.assertEqual(info.asset_digest, "a" * 64)
        self.assertTrue(info.checksum_url.endswith("SHA256SUMS.txt"))
        self.assertIn("Оптимизация", info.notes)
        self.assertIsNone(updater.find_available_update(releases, current_version="1.3 beta"))
        self.assertIsNone(updater.find_available_update([make_release("v1.2-beta")],
                                                        current_version=APP_VERSION))

    def test_check_for_update_with_fake_github(self):
        release = make_release("v1.3-beta", digest="b" * 64)
        url = "https://api.github.com/repos/Zukzer/repo/releases?per_page=20"
        opener = FakeOpener({url: [release]})
        info = updater.check_for_update("Zukzer/repo", current_version="1.2 beta", opener=opener)
        self.assertIsNotNone(info)
        self.assertEqual(info.version, "1.3-beta")
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(opener.requests[0][0], url)
        with self.assertRaises(updater.UpdateError):
            updater.check_for_update("", current_version="1.2 beta", opener=opener)
        with self.assertRaises(updater.UpdateError):
            updater.check_for_update("https://example.com/a/b", current_version="1.2 beta", opener=opener)

    def test_parse_sha256sums(self):
        digest = "c" * 64
        sums = updater.parse_sha256sums(
            f"# comment\n{digest}  FunPay-1.3-beta-win64.zip\n{'d' * 64} *SHA256SUMS.txt\nbad line\n")
        self.assertEqual(sums["funpay-1.3-beta-win64.zip"], digest)
        self.assertEqual(sums["sha256sums.txt"], "d" * 64)
        self.assertEqual(len(sums), 2)

    def test_prepare_update_downloads_and_extracts_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as zf:
                zf.writestr("FunPay-1.3-beta/FunPay.exe", b"MZ" + b"new-executable")
                zf.writestr("FunPay-1.3-beta/README.md", b"readme")
            zip_bytes = buffer.getvalue()
            digest = hashlib.sha256(zip_bytes).hexdigest()
            asset_url = "https://github.com/Zukzer/repo/releases/download/v1.3-beta/FunPay-1.3-beta-win64.zip"
            checksum_url = "https://github.com/Zukzer/repo/releases/download/v1.3-beta/SHA256SUMS.txt"
            info = updater.UpdateInfo(
                version="1.3-beta", tag="v1.3-beta", title="FunPay 1.3 beta",
                notes="", release_url="https://github.com/Zukzer/repo/releases/tag/v1.3-beta",
                asset_name="FunPay-1.3-beta-win64.zip", asset_url=asset_url,
                asset_size=len(zip_bytes), asset_digest="", checksum_url=checksum_url,
                version_key=(1, 3, 0),
            )
            opener = FakeOpener({
                checksum_url: f"{digest}  FunPay-1.3-beta-win64.zip\n".encode("utf-8"),
                asset_url: zip_bytes,
            })
            staged = updater.prepare_update(info, tmp, opener=opener)
            self.assertTrue(os.path.isfile(staged))
            with open(staged, "rb") as f:
                self.assertEqual(f.read(), b"MZ" + b"new-executable")
            self.assertTrue(staged.endswith("-new.exe"))

            bad_info = replace(info, asset_digest="0" * 64)
            opener2 = FakeOpener({
                checksum_url: f"{digest}  FunPay-1.3-beta-win64.zip\n".encode("utf-8"),
                asset_url: zip_bytes,
            })
            with self.assertRaises(updater.UpdateError):
                updater.prepare_update(bad_info, tmp, opener=opener2)

    def test_prepare_update_rejects_bad_hash_and_missing_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = updater.UpdateInfo(
                version="1.3-beta", tag="v1.3-beta", title="t", notes="", release_url="",
                asset_name="FunPay-1.3-beta-win64.zip",
                asset_url="https://github.com/Zukzer/repo/releases/download/v1.3-beta/FunPay-1.3-beta-win64.zip",
                asset_size=10, asset_digest="1" * 64, checksum_url="", version_key=(1, 3, 0),
            )
            opener = FakeOpener({info.asset_url: b"not-a-zip"})
            with self.assertRaises(updater.UpdateError):
                updater.prepare_update(info, tmp, opener=opener)

            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as zf:
                zf.writestr("FunPay-1.3-beta/README.md", b"no exe")
            zip_bytes = buffer.getvalue()
            h = hashlib.sha256(zip_bytes).hexdigest()
            info2 = replace(info, asset_size=len(zip_bytes), asset_digest=h)
            opener2 = FakeOpener({info2.asset_url: zip_bytes})
            with self.assertRaises(updater.UpdateError):
                updater.prepare_update(info2, tmp, opener=opener2)

    def test_apply_update_replaces_exe_and_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "FunPay.exe")
            staged = os.path.join(tmp, "data", "updates", "FunPay-1.3-beta-new.exe")
            os.makedirs(os.path.dirname(staged))
            with open(target, "wb") as f:
                f.write(b"old-exe")
            with open(staged, "wb") as f:
                f.write(b"new-exe")
            self.assertTrue(updater.apply_update(staged, target, old_pid=None, launch=False))
            with open(target, "rb") as f:
                self.assertEqual(f.read(), b"new-exe")
            with open(os.path.join(tmp, "data", "backups", "FunPay-before-update.exe"), "rb") as f:
                self.assertEqual(f.read(), b"old-exe")

    def test_parse_apply_update_args(self):
        self.assertIsNone(updater.parse_apply_update_args([]))
        self.assertEqual(
            updater.parse_apply_update_args(["--apply-update", "123", r"C:\FunPay\FunPay.exe"]),
            (123, r"C:\FunPay\FunPay.exe"),
        )
        with self.assertRaises(ValueError):
            updater.parse_apply_update_args(["--apply-update"])
        with self.assertRaises(ValueError):
            updater.parse_apply_update_args(["--apply-update", "bad", "x.exe"])

    def test_download_reports_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            url = "https://example.com/FunPay-1.4-beta-win64.zip"
            data = b"x" * 2500
            opener = FakeOpener({url: data})
            destination = os.path.join(tmp, "update.zip")
            seen = []
            total = updater._download_file(
                url, destination, opener=opener,
                progress=lambda received, expected: seen.append((received, expected)),
                expected_size=len(data),
            )
            self.assertEqual(total, len(data))
            self.assertTrue(seen)
            self.assertEqual(seen[-1], (len(data), len(data)))

    def test_health_marker_and_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            updater.write_health_marker(tmp, "1.4 beta")
            marker = os.path.join(tmp, "data", "update_ok.json")
            self.assertTrue(os.path.isfile(marker))
            with open(marker, "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f).get("version"), "1.4 beta")
            self.assertTrue(updater._wait_for_update_health(marker, timeout=0.1))

            class ExitedProcess:
                def poll(self):
                    return 1

            missing = os.path.join(tmp, "data", "missing.json")
            self.assertFalse(updater._wait_for_update_health(
                missing, ExitedProcess(), timeout=1.0))

    def test_apply_update_rolls_back_when_new_version_does_not_start(self):
        class FakeProcess:
            def poll(self):
                return 1

            def terminate(self):
                pass

            def wait(self, timeout=None):
                return 1

            def kill(self):
                pass

        calls = []

        def fake_popen(cmd, **kwargs):
            calls.append(cmd)
            return FakeProcess()

        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "FunPay.exe")
            staged = os.path.join(tmp, "data", "updates", "FunPay-1.4-beta-new.exe")
            os.makedirs(os.path.dirname(staged))
            with open(target, "wb") as f:
                f.write(b"old-exe")
            with open(staged, "wb") as f:
                f.write(b"MZnew-exe")
            with mock.patch.object(updater.subprocess, "Popen", side_effect=fake_popen):
                with self.assertRaises(updater.UpdateError) as ctx:
                    updater.apply_update(staged, target, old_pid=None, launch=True,
                                         health_timeout=0.2)
            self.assertIn("восстановлена", str(ctx.exception))
            with open(target, "rb") as f:
                self.assertEqual(f.read(), b"old-exe")
            self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
