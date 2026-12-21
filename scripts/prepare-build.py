"""Convert the tagged Windows CI job into one local action per x64 build."""

import json
import re
import runpy
import subprocess  # nosec B404
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import yaml

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "patches/qBittorrent-custom.patch"


def stamped_patch(tag: str) -> bytes:
    revision = runpy.run_path(str(ROOT / "scripts/check-release.py"))["revision"](tag)
    patch, count = re.subn(rb"(\+    inline constexpr int BUILD_REVISION = )\d+;",
                           lambda m: m[1] + str(revision).encode() + b";", PATCH.read_bytes())
    if count != 1:
        raise ValueError("Expected one Custom revision marker")
    return patch


def verify_patch(source: Path, tag: str, patch: Path) -> None:
    def git(*args: str) -> str:
        # Use the runner Git with explicit arguments and no shell.
        return subprocess.check_output(["git", *args], cwd=source, text=True).strip()  # nosec B603, B607

    if not re.fullmatch(r"release-[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("Invalid stable tag")
    if git("rev-parse", "HEAD") != git("rev-parse", f"refs/tags/{tag}^{{commit}}"):
        raise ValueError("Checkout does not match the release tag")
    git("apply", "--check", str(patch))
    git("apply", str(patch))
    git("diff", "--check")

    label = "Skip automatic hash check on startup"
    translation = "Пропускать автоматическую проверку хеша при запуске"
    tree = ET.parse(source / "src/lang/qbittorrent_ru.ts")
    messages = tree.findall("./context[name='AdvancedSettings']/message")
    if not any(m.findtext("source") == label and m.findtext("translation") == translation
               and (node := m.find("translation")) is not None and not node.get("type") for m in messages):
        raise ValueError("Missing Russian translation")
    updater = (source / "src/gui/programupdater.cpp").read_text(encoding="utf-8")
    if "https://api.github.com/repos/darkvegseo/qBittorrent/releases?" not in updater or "installer.verified(result.data)" not in updater:
        raise ValueError("Missing Custom release or SHA-256 check")
    translated = {m.findtext("source") for m in tree.findall("./context[name='ProgramUpdater']/message")
                  if (text := m.find("translation")) is not None and text.text and not text.get("type")}
    if not {"Installer SHA-256 verification failed. The file was not saved.", "Save verified installer"} <= translated:
        raise ValueError("Missing Russian installer messages")
    tests = (source / "test/CMakeLists.txt").read_text(encoding="utf-8")
    if "testcustomupdate.cpp" not in tests:
        raise ValueError("Missing Custom updater tests")
    gui = (source / "src/gui/advancedsettings.cpp").read_text(encoding="utf-8")
    session = (source / "src/base/bittorrent/sessionimpl.cpp").read_text(encoding="utf-8")
    if (f'tr("{label}")' not in gui or "setSkipHashCheckOnStartup(" not in gui
            or "skipHashCheckOnStartup()" not in session or "lt::torrent_flags::no_verify_files" not in session):
        raise ValueError("Missing startup hash check setting")


def windows_steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    steps = job["steps"]
    if not steps[0].get("uses", "").startswith("actions/checkout@"):
        raise ValueError("Expected initial checkout")
    result: list[dict[str, Any]] = []
    tested = False
    for step in steps[1:]:
        if step.get("uses", "").startswith("actions/upload-artifact@"):
            continue
        if "if" in step or "continue-on-error" in step:
            raise ValueError("Review conditional Windows steps")
        if step.get("uses", "").startswith("jurplel/install-qt-action@"):
            # lupdate.exe imports Qt6Qml.dll even for projects without QML sources.
            options = step["with"]
            archives = options.get("archives", "").split()
            if archives and "qtdeclarative" not in archives:
                options["archives"] += " qtdeclarative"
                options["cache-key-prefix"] = "qbt-qt-with-qml"
            result.append(step)
            result.append({
                "name": "Check Qt translation tools before compiling libtorrent",
                "shell": "pwsh",
                "run": '& "$env:Qt_ROOT_DIR/bin/lupdate.exe" -version',
            })
            continue
        if "run" in step:
            step.setdefault("shell", "pwsh")
            # PowerShell can otherwise hide a failed native command behind a later success.
            # Upstream intentionally retries extraction from a second Boost mirror.
            if step["name"] != "Install boost":
                step["run"] = "$PSNativeCommandUseErrorActionPreference = $true\n" + step["run"]
            if re.search(r"(?m)^cmake --build build --target check[ \t]*$", step["run"]):
                tested = "-DTESTING=ON" in step["run"]
        result.append(step)
    if not tested or result[-1]["name"] != "Create installer" or "makensis" not in result[-1]["run"]:
        raise ValueError("Expected upstream tests and NSIS installer")
    return result


def expand(value: Any, values: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        return {key: expand(item, values) for key, item in cast(dict[str, Any], value).items()}
    if isinstance(value, list):
        items = cast(Sequence[Any], value)
        return [expand(item, values) for item in items]
    if not isinstance(value, str):
        return value
    result = re.sub(r"\$\{\{\s*matrix\.(\w+)\.(\w+)\s*\}\}",
                    lambda m: str(values[m[1]][m[2]]), value)
    if "matrix." in result:
        raise ValueError("Unsupported matrix expression")
    return result


def prepare(source: Path, tag: str, output: Path) -> list[str]:
    content = stamped_patch(tag)
    with tempfile.TemporaryDirectory() as directory:
        patch = Path(directory) / "custom.patch"
        patch.write_bytes(content)
        verify_patch(source, tag, patch)
    workflow = (source / ".github/workflows/ci_windows.yaml").read_text(encoding="utf-8")
    job = yaml.safe_load(workflow)["jobs"]["ci"]
    matrix = job["strategy"]["matrix"]
    configs = [c for c in matrix["config"] if c["arch"] == "x64"]
    variants = matrix["libtorrent"]
    versions = [v["version"] for v in variants]
    if (set(matrix) != {"config", "libtorrent"} or len(configs) != 1
            or configs[0]["os"] != "windows-latest" or len(versions) != 3 or len(set(versions)) != 3
            or not all(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", v) for v in versions)):
        raise ValueError("Expected three distinct Windows x64 variants")
    env = "".join(f'"{key}={value}" >> $env:GITHUB_ENV\n' for key, value in job["env"].items())
    steps = [{"name": "Set upstream paths", "shell": "pwsh", "run": env}, *windows_steps(job)]
    output.mkdir()
    (output / "custom.patch").write_bytes(content)
    for variant in variants:
        version = variant["version"]
        # Never silently ship an unreviewed libtorrent version without the fix.
        dependency = ROOT / "patches" / f"libtorrent-{version}-selection.patch"
        (output / dependency.name).write_bytes(dependency.read_bytes())
        values = {"libtorrent": variant, "config": configs[0]}

        # Resolve matrix values before serializing, including empty build flags.
        action = {"name": "Windows CI", "description": tag,
                  "runs": {"using": "composite", "steps": expand(steps, values)}}
        install, = (s for s in action["runs"]["steps"] if s.get("name") == "Install libtorrent")
        anchor = 'cd ${{ env.libtorrent_path }}'
        if install["run"].count(anchor) != 1:
            raise ValueError("Unexpected libtorrent build directory")
        patch = f'"$env:GITHUB_WORKSPACE/custom-ci/{dependency.name}"'
        install["run"] = install["run"].replace(
            anchor, f"{anchor}\ngit apply --check {patch}\ngit apply {patch}")
        directory = output / variant["version"]
        directory.mkdir()
        (directory / "action.yml").write_text(yaml.safe_dump(action, sort_keys=False), encoding="utf-8")  # pyright: ignore[reportUnknownMemberType]
    return versions


if __name__ == "__main__":
    print(json.dumps(prepare(ROOT / "upstream-source", sys.argv[1], ROOT / "windows-actions")))
