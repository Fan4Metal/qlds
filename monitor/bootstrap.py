"""First start and background maintenance of the private dashboard."""
from datetime import datetime, timedelta, timezone
import gzip
from http.client import HTTPException, HTTPSConnection
import logging
import os
from pathlib import Path
import secrets
import socket
import tempfile
import time
from urllib.request import HTTPSHandler, Request, build_opener


def password(data, config):
    """The password of the panel and when it was written."""
    # Existing deployments may provision their password on the host, and the panel lets change it there.
    override = config / "password"
    if override.exists():
        return override.read_bytes().strip(), override.stat().st_mtime
    path = data / "password"
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=data) as tmp:
            tmp.write(secrets.token_urlsafe(27).encode() + b"\n")
            tmp.flush()
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
    return path.read_bytes().strip(), path.stat().st_mtime


def open_city(path):
    import maxminddb
    reader = maxminddb.open_database(str(path))
    if "city" not in reader.metadata().database_type.lower():
        reader.close()
        raise ValueError("Expected a City MMDB database")
    return reader


def cached_city(data, config, auto):
    manual = [config / "city.mmdb"]
    cached = sorted(data.glob("city-????-??.mmdb"), reverse=True)
    for path in (cached + manual if auto else manual + cached):
        if path.is_file():
            try:
                return open_city(path), path.name
            except Exception:
                logging.exception("Cannot read %s", path)
    return None, None


class SlowConnection(HTTPSConnection):
    def connect(self):
        super().connect()
        # The kernel must not fetch ahead of the slow reader, the filter would see that.
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16384)


class SlowHandler(HTTPSHandler):
    def https_open(self, request):
        return self.do_open(SlowConnection, request)


class Download:
    """A file read at no more than rate() bytes per second, None = as fast as possible.
    A broken transfer goes on from the same place."""
    def __init__(self, url, rate):
        self.url, self.rate = url, rate
        self.response = self.size = self.tag = None
        self.position = self.failures = self.ready = 0

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.close()

    def close(self):
        if self.response:
            self.response.close()
            self.response = None

    def open(self):
        headers = {"User-Agent": "QLDS-Monitor/1.0 (+https://github.com/fan4metal/qlds)"}
        if self.position:
            headers["Range"] = f"bytes={self.position}-"
            if self.tag:
                headers["If-Range"] = self.tag
        opener = build_opener(SlowHandler) if self.rate() else build_opener()
        self.response = opener.open(Request(self.url, headers=headers), timeout=30)
        if not self.position:
            self.size = int(self.response.headers.get("Content-Length") or 0)
            self.tag = self.response.headers.get("ETag")
        elif self.response.status != 206:
            raise ValueError("The file has changed during the download")

    def read(self, size):
        rate = self.rate()
        while True:
            try:
                if not self.response:
                    self.open()
                chunk = self.response.read(min(size, 4096) if rate else size)
                if not chunk and self.position < self.size:
                    raise ConnectionError("Download interrupted")
                break
            except (OSError, HTTPException) as error:
                self.close()
                if not self.position or self.failures == 6:
                    raise
                # The waits add up to an hour, longer than the usual ban.
                delay = 60 * 2 ** self.failures
                self.failures += 1
                logging.warning("GeoIP download interrupted (%s), going on in %d s", error, delay)
                time.sleep(delay)
        self.position += len(chunk)
        if chunk:
            self.failures = 0
        if rate:
            now = time.monotonic()
            # Lost time is not made up for, that would be a burst.
            self.ready = max(self.ready, now) + len(chunk) / rate
            time.sleep(self.ready - now)
        return chunk


def download_city(data, month, rate=lambda: None):
    url = f"https://download.db-ip.com/free/dbip-city-lite-{month}.mmdb.gz"
    dest = data / f"city-{month}.mmdb"
    tmp = data / ".city.download"
    try:
        # Stream to the volume, never hold the whole database in RAM.
        with Download(url, rate) as response, gzip.GzipFile(fileobj=response) as gz, tmp.open("wb") as out:
            while chunk := gz.read(256 * 1024):
                out.write(chunk)
                if out.tell() > 512 * 1024 * 1024:
                    raise ValueError("City database exceeds size limit")
        reader = open_city(tmp)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    for old in data.glob("city-????-??.mmdb"):
        if old != dest:
            try:
                old.unlink()
            except OSError:
                logging.warning("Cannot remove %s", old)
    return reader


def refresh_city(data, current, now, updates, rate=lambda: None):
    month = now.strftime("%Y-%m")
    previous = (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    for candidate in (month, previous):
        name = f"city-{candidate}.mmdb"
        if current == name or (candidate == previous and current):
            break
        try:
            if rate():
                logging.info("Loading GeoIP %s at %.2f Mbps, below the limit of the filter", candidate, rate() / 125000)
            reader = download_city(data, candidate, rate)
        except Exception as error:
            logging.warning("GeoIP %s unavailable (%s), keeping existing data", candidate, error)
            continue
        updates.put(reader)
        logging.info("Updated GeoIP to %s", candidate)
        return name
    return current


def maintain_city(data, current, updates, rate):
    while True:
        current = refresh_city(data, current, datetime.now(timezone.utc), updates, rate)
        # Recheck the calendar locally. Retry an unavailable release in six hours.
        time.sleep(21600)


if __name__ == "__main__":
    print(password(Path("/data"), Path("/config"))[0].decode())
