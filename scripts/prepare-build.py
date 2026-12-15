
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PATCH = ROOT / "patches" / "qBittorrent-custom.patch"
SOURCE = ROOT / "upstream-source"

def git(*args):
    subprocess.run(
        ["git", *args],
        cwd=SOURCE,
        check=True
    )

tag = sys.argv[1]

if not re.fullmatch(r"release-\d+\.\d+\.\d+", tag):
    raise RuntimeError(f"Invalid stable release: {tag}")

if not PATCH.is_file():
    raise RuntimeError("Custom patch not found")

if not SOURCE.is_dir():
    raise RuntimeError("Upstream source not found")

git("apply", "--check", str(PATCH))
git("apply", str(PATCH))

workflow = SOURCE / ".github" / "workflows" / "ci_windows.yaml"

content = workflow.read_text(encoding="utf-8")

old = "on: [pull_request, push]"
new = "on:\n  workflow_dispatch:"

if content.count(old) != 1:
    raise RuntimeError("Unsupported Windows workflow format")

workflow.write_text(
    content.replace(old, new, 1),
    encoding="utf-8"
)

git("diff", "--check")
git("diff", "--stat")

print(f"Successfully prepared {tag}")
