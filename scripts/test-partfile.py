"""Exercise a shared boundary piece using a loopback-only synthetic peer."""

import hashlib
import http.client
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def enc(x):
    if isinstance(x, str):
        x = x.encode()
    if isinstance(x, bytes):
        return str(len(x)).encode() + b":" + x
    if isinstance(x, int):
        return b"i" + str(x).encode() + b"e"
    if isinstance(x, list):
        return b"l" + b"".join(map(enc, x)) + b"e"
    return b"d" + b"".join(enc(k) + enc(x[k]) for k in sorted(x)) + b"e"


def sha(x):
    return hashlib.sha1(x, usedforsecurity=False).digest()


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def api(path, post=False):
    c = http.client.HTTPConnection("127.0.0.1", web, timeout=10)
    try:
        c.request("POST" if post else "GET", "/api/v2/" + path)
        res = c.getresponse()
        data = res.read()
        if res.status != 200:
            raise RuntimeError((res.status, data[:80]))
        return data
    finally:
        c.close()


def peer(digest):
    with socket.create_connection(("127.0.0.1", bt), timeout=7) as sock:

        def read(n):
            data = b""
            while len(data) < n:
                v = sock.recv(n - len(data))
                if not v:
                    raise EOFError
                data += v
            return data

        sock.sendall(
            b"\x13BitTorrent protocol"
            + bytes(8)
            + digest
            + b"-Q60000-"
            + os.urandom(12)
        )
        assert read(68)[28:48] == digest
        sock.sendall(struct.pack("!IB", 1, 2))
        end = time.monotonic() + 15
        while time.monotonic() < end:
            size = struct.unpack("!I", read(4))[0]
            msg = read(size)
            if msg == b"\1":
                sock.sendall(struct.pack("!IBIII", 13, 6, 0, 0, 16384))
            elif msg[:1] == b"\7":
                assert msg[1:9] == bytes(8) and msg[9:] == data
                return True
        raise TimeoutError


def upload(digest):
    """Offer one real piece, including the bytes that must go into the part file."""
    with socket.create_connection(("127.0.0.1", bt), timeout=15) as sock:

        def read(n):
            data = b""
            while len(data) < n:
                v = sock.recv(n - len(data))
                if not v:
                    raise EOFError
                data += v
            return data

        sock.sendall(
            b"\x13BitTorrent protocol"
            + bytes(8)
            + digest
            + b"-Q60000-"
            + os.urandom(12)
        )
        assert read(68)[28:48] == digest
        sock.sendall(struct.pack("!IBBIB", 2, 5, 128, 1, 1))
        while True:
            msg = read(struct.unpack("!I", read(4))[0])
            if msg[:1] == b"\6":
                piece, off, size = struct.unpack("!III", msg[1:])
                assert (piece, off, size) == (0, 0, len(data))
                sock.sendall(struct.pack("!IBII", 9 + size, 7, piece, off) + data)
                break
        for _ in range(60):
            if json.loads(api("torrents/info"))[0]["progress"] == 1:
                return
            time.sleep(0.5)
        raise RuntimeError("No verified piece after upload")


exe = Path(sys.argv[1]).resolve(strict=True)
mode = sys.argv[2]
count = int(sys.argv[3]) if len(sys.argv) > 3 else 1
duration = int(sys.argv[4]) if len(sys.argv) > 4 else 0
if not __debug__:
    raise RuntimeError("Test assertions must be enabled")
if (
    mode not in ("parts", "control", "existing", "missing", "write")
    or count < 1
    or duration < 0
    or (count > 1 and mode != "parts")
):
    raise ValueError(
        "Use parts for load testing and a single torrent for other scenarios"
    )
root = Path(tempfile.mkdtemp(prefix="qbt6-"))
print(root, mode, flush=True)
profile = root / "qBittorrent"
config = profile / "config"
backup = profile / "data/BT_backup"
payload = root / "payload"
for folder in (config, backup, payload):
    folder.mkdir(parents=True)
web, bt = port(), port()
while web == bt:
    bt = port()
(config / "qBittorrent.ini").write_text(rf"""[Preferences]
Advanced\SkipHashCheckOnStartup={"false" if mode == "control" else "true"}
Advanced\updateCheck=false
Connection\ResolvePeerCountries=false
[WebUI]
Enabled=true
Address=127.0.0.1
Port={web}
LocalHostAuth=false
Password_PBKDF2=@ByteArray({os.urandom(16).hex()}:{os.urandom(32).hex()})
[Network]
PortForwardingEnabled=false
[BitTorrent]
Session\InterfaceAddress=127.0.0.1
Session\Port={bt}
Session\DHTEnabled=false
Session\PeXEnabled=false
Session\LSDEnabled=false
Session\QueueingSystemEnabled=false
Session\IgnoreLimitsOnLAN=true
[LegalNotice]
Accepted=true
""")
data = os.urandom(16384)
ids = []
for i in range(count):
    name = f"lab{i:05d}"
    info = enc(
        {
            "files": [
                {"length": 8192, "path": ["wanted"]},
                {"length": 24576, "path": ["skipped"]},
            ],
            "name": name,
            "piece length": 16384,
            "pieces": sha(data) + sha(bytes(16384)),
            "private": 1,
        }
    )
    digest = sha(info)
    ids.append(digest)
    (payload / name).mkdir()
    (payload / name / "wanted").write_bytes(data[:8192])
    if mode == "existing":
        (payload / name / "skipped").write_bytes(data[8192:] + bytes(16384))
    elif mode not in ("missing", "write"):
        (payload / ("." + digest.hex() + ".parts")).write_bytes(
            struct.pack("!4I", 2, 16384, 0, 0xFFFFFFFF).ljust(1024, b"\0") + data
        )
    (backup / (digest.hex() + ".torrent")).write_bytes(b"d4:info" + info + b"e")
    (backup / (digest.hex() + ".fastresume")).write_bytes(
        enc(
            {
                "auto_managed": 0,
                "file-format": "libtorrent resume file",
                "file-version": 1,
                "completed_time": int(time.time()) - 86400,
                "file_priority": [1, 0],
                "info-hash": digest,
                "paused": int(i >= 650),
                "pieces": bytes(2) if mode == "write" else b"\1\0",
                "qBt-savePath": payload.as_posix(),
                "save_path": payload.as_posix(),
            }
        )
    )

for cycle in range(2):
    start = time.monotonic()
    proc = subprocess.Popen(
        [
            str(exe),
            f"--profile={root}",
            f"--webui-port={web}",
            f"--torrenting-port={bt}",
            "--no-splash",
        ],
        cwd=root,
        env=dict(os.environ, QT_QPA_PLATFORM="windows:darkmode=0"),
        creationflags=subprocess.CREATE_NO_WINDOW,
        startupinfo=subprocess.STARTUPINFO(
            dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0
        ),
    )
    try:
        while time.monotonic() - start < (360 if count > 100 else 60):
            if proc.poll() is not None:
                raise RuntimeError(proc.returncode)
            try:
                torrents = json.loads(api("torrents/info"))
            except OSError:
                continue
            if (
                mode == "write"
                and cycle == 0
                and len(torrents) == 1
                and torrents[0]["state"] in ("forcedDL", "stalledDL", "downloading")
            ):
                upload(ids[0])
                break
            if len(torrents) == count and all(
                x["progress"] == 1 and "checking" not in x["state"] for x in torrents
            ):
                break
            time.sleep(2 if count > 100 else 0.25)
        else:
            raise RuntimeError("startup")
        print(
            "ready",
            cycle,
            round(time.monotonic() - start, 2),
            len(torrents),
            torrents[0]["state"],
            bt,
            flush=True,
        )
        assert sum(not t["state"].startswith("stopped") for t in torrents) == min(
            count, 650
        )
        files = json.loads(api("torrents/files?hash=" + ids[0].hex()))
        assert [f["priority"] > 0 for f in files] == [True, False]
        n = 0
        until = time.monotonic() + (duration if cycle else 0)
        while True:
            try:
                ok = peer(ids[n % min(count, 650)])
            except (OSError, EOFError, TimeoutError):
                if mode != "missing":
                    raise
                ok = False
            assert ok == (mode != "missing")
            n += 1
            if n % 100 == 0:
                rows = json.loads(api("torrents/info"))
                active = sum(
                    t["progress"] == 1
                    and t["state"] in ("forcedUP", "uploading", "stalledUP")
                    for t in rows
                )
                print(
                    "elapsed",
                    round(time.monotonic() - start, 1),
                    "blocks",
                    n,
                    "active",
                    active,
                    flush=True,
                )
                assert active == min(count, 650) and len(rows) == count
            if time.monotonic() >= until:
                break
            time.sleep(0.15)
        time.sleep(1)
        assert proc.poll() is None
        if mode == "missing":
            log = (profile / "data/logs/qbittorrent.log").read_text(encoding="utf-8")
            if "partfile_read" not in log:
                raise RuntimeError("No confirmed part-file read failure")
        print("verified", n, flush=True)
    finally:
        if proc.poll() is None:
            try:
                api("app/shutdown", True)
            except (OSError, RuntimeError):
                proc.terminate()
        print("exit", hex(proc.wait(timeout=30) & 0xFFFFFFFF), flush=True)
        assert proc.returncode == 0
    if mode == "write":
        assert (payload / ("." + ids[0].hex() + ".parts")).is_file()
        assert (payload / "lab00000" / "wanted").read_bytes() == data[:8192]
        assert not (payload / "lab00000" / "skipped").exists()
    if mode == "missing":
        break
