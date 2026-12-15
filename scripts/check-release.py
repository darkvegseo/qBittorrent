import json
import re
import urllib.request

url = "https://api.github.com/repos/qbittorrent/qBittorrent/releases/latest"

request = urllib.request.Request(
    url,
    headers={"User-Agent": "qBittorrent-custom-updater"}
)

with urllib.request.urlopen(request, timeout=30) as response:
    release = json.load(response)

tag = release["tag_name"]

if release["prerelease"] or release["draft"]:
    raise RuntimeError("Not a stable release")

if not re.fullmatch(r"release-\d+\.\d+\.\d+", tag):
    raise RuntimeError(f"Unexpected release tag: {tag}")

print(tag)