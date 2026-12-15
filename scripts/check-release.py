"""Report a stable upstream tag only when the fork needs a new release."""

import json
import os
import re
import urllib.request
from typing import Any


def request(path: str) -> Any:
    headers = {"User-Agent": "qBittorrent-custom-updater"}
    if token := os.getenv("GH_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    url = f"https://api.github.com/repos/{path}"
    # The scheme and API host are fixed above.
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as response:  # nosec B310
        return json.load(response)


def pending_tag(repository: str) -> str:
    release = request("qbittorrent/qBittorrent/releases/latest")
    tag: str = release["tag_name"]
    if release["draft"] or release["prerelease"] or not re.fullmatch(r"release-[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError(f"Unexpected upstream release: {tag}")

    # List releases so that an interrupted upload is visible with write access.
    page = 1
    while True:
        releases = request(f"{repository}/releases?per_page=100&page={page}")
        for item in releases:
            if item["tag_name"] in (tag, f"custom-{tag}"):
                if item["draft"]:
                    raise RuntimeError(f"Review existing draft: {item['tag_name']}")
                return ""
        if len(releases) < 100:
            return tag
        page += 1


if __name__ == "__main__":
    print(pending_tag(os.environ["GITHUB_REPOSITORY"]))
