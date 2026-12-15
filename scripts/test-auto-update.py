"""Offline checks. Run with Python, PyYAML and the release-5.3.1 tag available."""

from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml


HERE = Path(__file__).resolve().parent
pending_tag = runpy.run_path(str(HERE / "check-release.py"))["pending_tag"]
prepare = runpy.run_path(str(HERE / "prepare-build.py"))["prepare"]
TAG = "release-5.3.1"
STABLE = {"tag_name": TAG, "draft": False, "prerelease": False}


class ReleaseTests(unittest.TestCase):
    def check_release(self, *responses):
        mock = Mock(side_effect=responses)
        with patch.dict(pending_tag.__globals__, request=mock):
            return pending_tag("owner/fork")

    def test_new(self):
        self.assertEqual(self.check_release(STABLE, []), TAG)

    def test_published(self):
        self.assertEqual(self.check_release(STABLE, [STABLE]), "")
        older = [dict(STABLE, tag_name="older")] * 100
        self.assertEqual(self.check_release(STABLE, older, [dict(STABLE, tag_name="custom-" + TAG)]), "")

    def test_invalid(self):
        for changes in ({"draft": True}, {"prerelease": True}, {"tag_name": TAG + "rc1"}):
            with self.assertRaises(ValueError):
                self.check_release(dict(STABLE, **changes))

    def test_failed_upload(self):
        with self.assertRaises(RuntimeError):
            self.check_release(STABLE, [dict(STABLE, draft=True)])

    def test_api_error(self):
        with self.assertRaises(OSError):
            self.check_release(STABLE, OSError("API unavailable"))


class BuildTests(unittest.TestCase):
    def test_tagged_workflow(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            output = Path(directory) / "actions"
            subprocess.run(["git", "clone", "--quiet", "--shared", "--no-checkout",
                            str(HERE.parent), str(source)], check=True)
            subprocess.run(["git", "checkout", "--quiet", "--detach", TAG], cwd=source, check=True)
            versions = prepare(source, TAG, output)
            self.assertCountEqual(versions, ["2.1.2", "2.0.15", "1.2.20"])
            for version in versions:
                content = (output / version / "action.yml").read_text(encoding="utf-8")
                self.assertNotIn("matrix.", content)
                steps = yaml.safe_load(content)["runs"]["steps"]
                qt = next(s for s in steps if s["name"] == "Install Qt")
                self.assertEqual(qt["with"]["archives"].split(),
                                 ["qtbase", "qtsvg", "qttools", "qtdeclarative"])
                self.assertIn("lupdate.exe", steps[steps.index(qt) + 1]["run"])
                self.assertIn(f"x64_libtorrent-{version}-setup.exe", steps[-1]["run"])
                self.assertTrue(all(s.get("shell") == "pwsh" for s in steps if "run" in s))
                build = next(s for s in steps if s["name"] == "Build qBittorrent")
                self.assertIn("--target check", build["run"])
                self.assertIn("$PSNativeCommandUseErrorActionPreference = $true", build["run"])
            with self.assertRaises(subprocess.CalledProcessError):
                prepare(source, TAG, output)


if __name__ == "__main__":
    unittest.main()
