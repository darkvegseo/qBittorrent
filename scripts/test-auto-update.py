"""Offline checks. Run with Python, PyYAML and the release-5.3.1 tag available."""

import hashlib
import os
import runpy
import subprocess  # nosec B404
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

HERE = Path(__file__).resolve().parent
pending_tag = runpy.run_path(str(HERE / "check-release.py"))["pending_tag"]
prepare = runpy.run_path(str(HERE / "prepare-build.py"))["prepare"]
verify = runpy.run_path(str(HERE / "verify-draft.py"))["verify"]
TAG = "release-5.3.1"
STABLE = {"tag_name": TAG, "draft": False, "prerelease": False}


class ReleaseTests(unittest.TestCase):
    def check_release(self, *responses: object) -> str:
        mock = Mock(side_effect=responses)
        with patch.dict(pending_tag.__globals__, request=mock):
            tag: str = pending_tag("owner/fork")
            return tag

    def test_new(self) -> None:
        self.assertEqual(self.check_release(STABLE, []), TAG)

    def test_revisions(self) -> None:
        previous = dict(STABLE, tag_name="custom-" + TAG)
        self.assertEqual(self.check_release(STABLE, [previous]), TAG)
        self.assertEqual(self.check_release(STABLE, [dict(previous, tag_name="custom-" + TAG + "-r10")]), "")
        for number in (2, 3, 4, 5):
            self.assertEqual(self.check_release(STABLE, [dict(previous, tag_name=f"custom-{TAG}-r{number}")]), TAG)
        future = dict(STABLE, tag_name="release-5.3.2")
        self.assertEqual(self.check_release(future, [previous]), "release-5.3.2")
        self.assertEqual(self.check_release(future, [dict(future, tag_name="custom-release-5.3.2")]), "")
        stamp = prepare.__globals__["stamped_patch"]
        self.assertIn(b"BUILD_REVISION = 6;", stamp(TAG))
        self.assertIn(b"BUILD_REVISION = 1;", stamp("release-5.3.2"))

    def test_published(self) -> None:
        self.assertEqual(self.check_release(STABLE, [STABLE]), TAG)
        older = [dict(STABLE, tag_name="older")] * 100
        self.assertEqual(self.check_release(STABLE, older, [dict(STABLE, tag_name="custom-" + TAG + "-r6")]), "")

    def test_invalid(self) -> None:
        for changes in ({"draft": True}, {"prerelease": True}, {"tag_name": TAG + "rc1"}):
            with self.assertRaises(ValueError):
                self.check_release(dict(STABLE, **changes))

    def test_failed_upload(self) -> None:
        with self.assertRaises(RuntimeError):
            self.check_release(STABLE, [dict(STABLE, tag_name="custom-" + TAG + "-r6", draft=True)])

    def test_api_error(self) -> None:
        with self.assertRaises(OSError):
            self.check_release(STABLE, OSError("API unavailable"))


class BuildTests(unittest.TestCase):
    def test_build_policy(self) -> None:
        workflow = HERE.parent / ".github/workflows/auto_update.yaml"
        config = yaml.safe_load(workflow.read_text(encoding="utf-8"))
        jobs = config["jobs"]
        triggers = config[True]  # YAML 1.1 reads the unquoted key "on" as True.
        self.assertEqual(triggers["schedule"], [{"cron": "17 */6 * * *"}])
        self.assertIs(triggers["workflow_dispatch"]["inputs"]["publish"]["default"], False)
        self.assertEqual(config["permissions"], {"contents": "read"})
        self.assertIs(jobs["build"]["strategy"]["fail-fast"], False)
        publish = jobs["publish"]
        self.assertEqual(publish["needs"], ["prepare", "build"])
        self.assertEqual(publish["permissions"], {"contents": "write"})
        self.assertEqual(publish["if"],
                         "success() && needs.prepare.result == 'success' && needs.build.result == 'success' && "
                         "needs.prepare.outputs.tag != '' && vars.QBT_AUTO_PUBLISH == 'true' && "
                         "(github.event_name == 'schedule' || (github.event_name == 'workflow_dispatch' && inputs.publish))")

    def test_draft(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            files = [Path(directory) / f"{index}.exe" for index in range(3)]
            assets: list[dict[str, object]] = []
            for path in files:
                data = b"MZ" + path.name.encode()
                path.write_bytes(data)
                assets.append({"name": path.name, "size": len(data), "state": "uploaded",
                               "digest": "sha256:" + hashlib.sha256(data).hexdigest()})
            draft = dict(STABLE, tag_name="custom-" + TAG + "-r6", draft=True, target_commitish="sha", assets=assets)
            verify(draft, TAG, "sha", files)
            for changes in ({"draft": False}, {"target_commitish": "other"}, {"assets": assets[:2]},
                            {"assets": [assets[0]] * 3}, {"tag_name": "other"}):
                with self.assertRaises(ValueError):
                    verify(dict(draft, **changes), TAG, "sha", files)
            files[0].write_bytes(b"MZ9.exe")
            with self.assertRaises(ValueError):
                verify(draft, TAG, "sha", files)

    def test_tagged_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            output = Path(directory) / "actions"
            # CI checks out upstream separately. Offline runs can use a local tagged checkout.
            upstream = Path(os.environ.get("QBT_UPSTREAM_SOURCE", HERE.parent)).resolve(strict=True)
            ref = f"refs/tags/{TAG}"
            subprocess.run(["git", "init", "--quiet", str(source)], check=True)  # nosec B603, B607
            subprocess.run(["git", "fetch", "--quiet", "--depth=1", "--no-tags", str(upstream), f"{ref}:{ref}"],
                           cwd=source, check=True)  # nosec B603, B607
            commit = subprocess.check_output(
                ["git", "rev-parse", "--verify", f"{ref}^{{commit}}"],
                cwd=source, text=True).strip()  # nosec B603, B607
            self.assertEqual(commit, "f3cfbccd42dc07e7aa174b525f6d6dfd2d0595a0")
            subprocess.run(["git", "checkout", "--quiet", "--detach", commit],
                           cwd=source, check=True)  # nosec B603, B607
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
                dependency = f"libtorrent-{version}-selection.patch"
                install = next(s for s in steps if s["name"] == "Install libtorrent")
                self.assertIn(f'git apply --check "$env:GITHUB_WORKSPACE/custom-ci/{dependency}"', install["run"])
                self.assertTrue((output / dependency).is_file())
                build = next(s for s in steps if s["name"] == "Build qBittorrent")
                self.assertIn("--target check", build["run"])
                self.assertIn("$PSNativeCommandUseErrorActionPreference = $true", build["run"])
            with self.assertRaises(subprocess.CalledProcessError):
                prepare(source, TAG, output)


if __name__ == "__main__":
    unittest.main()
