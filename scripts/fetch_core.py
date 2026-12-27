"""Build-time helper: download a pinned release file, verify its SHA-256, install it. Only the standard library is needed,
so the image build depends neither on apt nor on curl/unzip.

    fetch_core.py URL SHA256 --file /usr/local/bin/hysteria
    fetch_core.py URL SHA256 --zip xray=/usr/local/bin/xray geoip.dat=/usr/local/share/xray/geoip.dat
"""
import hashlib
import io
import os
import sys
import time
import urllib.request
import zipfile


def download(url: str, tries: int = 5) -> bytes:
    for n in range(1, tries + 1):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read()
        except Exception as exc:
            if n == tries:
                raise SystemExit(f"download failed after {tries} tries: {url}: {exc}")
            print(f"download try {n} failed ({exc}), retrying", file=sys.stderr)
            time.sleep(3 * n)
    raise SystemExit("unreachable")


def put(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    os.chmod(path, 0o755 if "/bin/" in path else 0o644)


def main() -> None:
    url, sha, mode, *targets = sys.argv[1:]
    data = download(url)
    got = hashlib.sha256(data).hexdigest()
    if got != sha.lower():
        raise SystemExit(f"checksum mismatch for {url}: expected {sha}, got {got}")
    if mode == "--file":
        put(targets[0], data)
    elif mode == "--zip":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for t in targets:
                name, _, path = t.partition("=")
                put(path, z.read(name))
    else:
        raise SystemExit(f"unknown mode {mode}")
    print("installed", ", ".join(targets))


if __name__ == "__main__":
    main()
