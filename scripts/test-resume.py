"""Exercise a freshly built Windows GUI in a disposable, loopback-only profile."""

import hashlib
import http.client
import json
import os
import socket
import subprocess  # nosec B404
import sys
import tempfile
import time
from pathlib import Path


def string(data: bytes) -> bytes:
    return str(len(data)).encode() + b":" + data


def fixture(root: Path, port: int) -> list[str]:
    profile = root / "qBittorrent"
    config = profile / "config"
    backup = profile / "data/BT_backup"
    payload = root / "payload"
    for folder in (config, backup, payload):
        folder.mkdir(parents=True)
    (config / "qBittorrent.ini").write_text(rf"""[Preferences]
Advanced\SkipHashCheckOnStartup=true
Advanced\updateCheck=false
Connection\ResolvePeerCountries=false
[WebUI]
Enabled=true
Address=127.0.0.1
Port={port}
LocalHostAuth=false
Password_PBKDF2=@ByteArray({os.urandom(16).hex()}:{os.urandom(32).hex()})
[Network]
PortForwardingEnabled=false
[BitTorrent]
Session\InterfaceAddress=127.0.0.1
Session\DHTEnabled=false
Session\PeXEnabled=false
Session\LSDEnabled=false
Session\QueueingSystemEnabled=false
[LegalNotice]
Accepted=true
""", encoding="utf-8")
    hashes: list[str] = []
    path = string(payload.as_posix().encode())
    for name, pieces, size in (("moved", b"", 4), ("partial", b"\1\1\0\0", 2),
                               ("complete", b"\1" * 4, 4), ("stale", bytes(4), 4),
                               ("selected", b"\1\1\0\0", 2), ("imported", b"", 2)):
        data = os.urandom(65536)
        target = payload / name
        layout = b"6:lengthi65536e"
        priorities = b""
        if name in ("selected", "imported"):
            target.mkdir()
            target /= "wanted"
            layout = (b"5:filesld6:lengthi32768e4:pathl6:wantedee"
                      b"d6:lengthi32768e4:pathl7:skippedeee")
            priorities = b"13:file_priorityli1ei0ee"
        target.write_bytes(data[:size * 16384])
        # BitTorrent v1 mandates SHA-1 for piece and info hashes.
        digests = b"".join(hashlib.sha1(data[i:i + 16384], usedforsecurity=False).digest()
                           for i in range(0, len(data), 16384))
        info = (b"d" + layout + b"4:name" + string(name.encode())
                + b"12:piece lengthi16384e6:pieces" + string(digests) + b"7:privatei1ee")
        digest = hashlib.sha1(info, usedforsecurity=False).digest()
        hashes.append(digest.hex())
        (backup / f"{digest.hex()}.torrent").write_bytes(b"d4:info" + info + b"e")
        paused = b"0" if name == "complete" else b"1"
        resume = (b"d12:auto_managedi0e11:file-format22:libtorrent resume file12:file-versioni1e"
                  + priorities + b"9:info-hash" + string(digest) + b"6:pausedi" + paused + b"e"
                  + (b"6:pieces" + string(pieces) if pieces else b"")
                  + b"12:qBt-savePath" + path + b"9:save_path" + path + b"e")
        (backup / f"{digest.hex()}.fastresume").write_bytes(resume)
    return hashes


def test(executable: Path, root: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    hashes = fixture(root, port)

    def api(endpoint: str, post: bool = False) -> bytes:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("POST" if post else "GET", "/api/v2/" + endpoint,
                               "hashes=" + "%7C".join(hashes) if post else None,
                               {"Content-Type": "application/x-www-form-urlencoded"})
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError(f"{endpoint}: {response.status}")
            return response.read()
        finally:
            connection.close()

    def wait_for(stage: str, expected: dict[str, float]) -> None:
        deadline = time.monotonic() + 40
        states = {}
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"Exited with {process.returncode}")
            time.sleep(0.3)
            try:
                rows = json.loads(api("torrents/info"))
            except ConnectionRefusedError:
                continue
            if {row["hash"] for row in rows} != set(hashes):
                continue
            states = {row["name"]: (row["progress"], row["state"]) for row in rows}
            if any(state.startswith("checking") for _, state in states.values()):
                continue
            if stage == "startup" and states["moved"][1] != "stoppedDL":
                continue
            if stage != "startup" and any(state.startswith("stopped") for _, state in states.values()):
                continue
            if all(states[name][0] == value for name, value in expected.items()):
                print(stage, states, flush=True)
                return
        raise RuntimeError(f"{stage}: {states}")

    def check_selection() -> None:
        for digest in hashes[-2:]:
            files = json.loads(api(f"torrents/files?hash={digest}"))
            if len(files) != 2 or files[0]["priority"] == 0 or files[1]["priority"] != 0:
                raise RuntimeError("File selection changed")

    def launch() -> subprocess.Popen[bytes]:
        return subprocess.Popen([str(executable), f"--profile={root}", f"--webui-port={port}",
                                 "--no-splash"], cwd=root)  # nosec B603

    process = launch()
    try:
        expected = {"complete": 1.0, "partial": 0.5, "selected": 1.0}
        wait_for("startup", expected)
        check_selection()
        api("app/shutdown", True)
        process.wait(timeout=20)
        process = launch()
        wait_for("startup", expected)
        api("torrents/start", True)
        expected["moved"] = 1.0
        expected["imported"] = 1.0
        wait_for("resume", expected)
        check_selection()
        api("torrents/recheck", True)
        expected["stale"] = 1.0
        wait_for("manual recheck", expected)
        check_selection()
        api("app/shutdown", True)
        process.wait(timeout=20)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        test(Path(sys.argv[1]).resolve(strict=True), Path(directory))
