"""First start and background maintenance of the private dashboard."""
from datetime import datetime, timedelta, timezone
import gzip
import logging
import os
from pathlib import Path
import secrets
import tempfile
import time
from urllib.request import Request, urlopen


def password(data, config):
    # Existing deployments may provision their password on the host.
    override = config / "password"
    if override.exists():
        return override.read_bytes().strip()
    path = data / "password"
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=data) as tmp:
            tmp.write(secrets.token_urlsafe(27).encode() + b"\n")
            tmp.flush()
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
    return path.read_bytes().strip()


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


def download_city(data, month):
    url = f"https://download.db-ip.com/free/dbip-city-lite-{month}.mmdb.gz"
    request = Request(url, headers={"User-Agent": "QLDS-Monitor/1.0 (+https://github.com/fan4metal/qlds)"})
    dest = data / f"city-{month}.mmdb"
    tmp = data / ".city.download"
    try:
        # Stream to the volume, never hold the whole database in RAM.
        with urlopen(request, timeout=30) as response, gzip.GzipFile(fileobj=response) as gz, tmp.open("wb") as out:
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


def refresh_city(data, current, now, updates):
    month = now.strftime("%Y-%m")
    previous = (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    for candidate in (month, previous):
        name = f"city-{candidate}.mmdb"
        if current == name or (candidate == previous and current):
            break
        try:
            reader = download_city(data, candidate)
        except Exception as error:
            logging.warning("GeoIP %s unavailable (%s), keeping existing data", candidate, error)
            continue
        updates.put(reader)
        logging.info("Updated GeoIP to %s", candidate)
        return name
    return current


def maintain_city(data, current, updates):
    while True:
        current = refresh_city(data, current, datetime.now(timezone.utc), updates)
        # Recheck the calendar locally. Retry an unavailable release in six hours.
        time.sleep(21600)


if __name__ == "__main__":
    print(password(Path("/data"), Path("/config")).decode())
