"""Verify the exact draft and all three uploaded installers before making it public."""

import hashlib
import os
import runpy
import sys
from pathlib import Path
from typing import Any

checker = runpy.run_path(str(Path(__file__).with_name("check-release.py")))
request = checker["request"]


def verify(draft: dict[str, Any], tag: str, commit: str, files: list[Path]) -> None:
    if (draft["draft"] is not True or draft["prerelease"] is not False
            or draft["tag_name"] != checker["custom_tag"](tag) or draft["target_commitish"] != commit):
        raise ValueError("Unexpected release draft")
    expected = {path.name: path for path in files}
    assets = draft["assets"]
    if len(expected) != 3 or len(assets) != 3 or {a["name"] for a in assets} != set(expected):
        raise ValueError("Expected exactly three matching installers")
    for asset in assets:
        path = expected[asset["name"]]
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if (asset["state"] != "uploaded" or asset["size"] != path.stat().st_size
                or asset["digest"] != f"sha256:{digest}"):
            raise ValueError(f"Upload verification failed for {path.name}")


if __name__ == "__main__":
    release = request(f"{os.environ['GITHUB_REPOSITORY']}/releases/{int(sys.argv[1])}")
    verify(release, os.environ["TAG"], os.environ["GITHUB_SHA"], [Path(arg) for arg in sys.argv[2:]])
