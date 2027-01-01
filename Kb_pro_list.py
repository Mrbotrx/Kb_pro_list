#!/usr/bin/env python3

import os
import re
import time
import hashlib
import shutil
import requests

from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse, unquote
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parent

OUTPUT = ROOT / "KALLYAN-IPTV" / "palylist.m3u"
LOGO_DIR = ROOT / "Kallyan Logo"

SOURCE_URL = os.getenv("SOURCE_M3U_URL", "")

FALLBACK_LOGO = (
    "https://raw.githubusercontent.com/Mrbotrx/Mrbotrx/"
    "refs/heads/main/IPTV_LINKS_LOGO.jpg"
)

KALLYAN_VIDEO = (
    "https://github.com/Mrbotrx/Mrbotrx/raw/refs/heads/main/"
    "IPTV_LINKS_VIDEO.mp4"
)

FACEBOOK = "https://www.facebook.com/kallyan.biswas.28"

TIMEOUT = 10
WORKERS = 32
INTERVAL = 24 * 60

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "KALLYAN-IPTV-Builder/1.0"
})


def log(message):
    print(f"[KALLYAN IPTV] {message}")


def fetch_playlist():

    if not SOURCE_URL:
        raise RuntimeError("SOURCE_M3U_URL secret missing")

    response = SESSION.get(
        SOURCE_URL,
        timeout=30
    )

    response.raise_for_status()

    if "#EXTM3U" not in response.text[:500]:
        raise RuntimeError("Invalid M3U source")

    return response.text


def parse_playlist(content):

    channels = []
    current = None

    for line in content.splitlines():

        line = line.strip()

        if line.startswith("#EXTINF:"):
            current = line

        elif line and not line.startswith("#") and current:

            attrs = dict(
                re.findall(
                    r'([\w-]+)="([^"]*)"',
                    current
                )
            )

            name = (
                attrs.get("tvg-name")
                or current.split(",", 1)[-1].strip()
            )

            group = attrs.get("group-title", "All")
            logo = attrs.get("tvg-logo", "")

            channels.append({
                "name": name.strip(),
                "group": group.strip() or "All",
                "logo": logo.strip(),
                "stream": line
            })

            current = None

    return channels


def is_blocked(channel):

    name = channel["name"].lower()
    url = unquote(channel["stream"].lower())

    if name == "ireentv promo":
        return True

    if "ireentvlive.pages.dev/promo/master.m3u8" in url:
        return True

    blocked = [
        "promo",
        "advertisement",
        "advert",
        "sponsor",
        "edge-cache",
        "edge_cache",
        "cookie=",
        "/cookie/"
    ]

    return any(
        word in name or word in url
        for word in blocked
    )


def check_channel(channel):

    try:

        response = requests.get(
            channel["stream"],
            headers={
                "User-Agent": "Mozilla/5.0",
                "Range": "bytes=0-4095"
            },
            timeout=TIMEOUT,
            stream=True,
            allow_redirects=True
        )

        if response.status_code not in (200, 206):
            response.close()
            return False

        data = next(
            response.iter_content(4096),
            b""
        )

        response.close()

        if not data:
            return False

        parsed = urlparse(channel["stream"])

        if parsed.path.lower().endswith(
            (".m3u8", ".m3u")
        ):
            if b"#EXTM3U" not in data:
                return False

        return True

    except requests.RequestException:
        return False


def download_logo(channel, staging):

    logo = channel["logo"]

    if not logo.startswith(("http://", "https://")):
        return FALLBACK_LOGO

    try:

        response = requests.get(
            logo,
            timeout=15,
            headers={"User-Agent": "Mozilla/5.0"}
        )

        response.raise_for_status()

        if not response.headers.get(
            "Content-Type", ""
        ).startswith("image/"):
            return FALLBACK_LOGO

        if len(response.content) > 4 * 1024 * 1024:
            return FALLBACK_LOGO

        extension = Path(
            urlparse(response.url).path
        ).suffix.lower()

        if extension not in (
            ".png", ".jpg", ".jpeg", ".webp", ".gif"
        ):
            extension = ".jpg"

        slug = re.sub(
            r"[^a-z0-9]+",
            "-",
            channel["name"].lower()
        ).strip("-")[:40]

        digest = hashlib.sha256(
            logo.encode()
        ).hexdigest()[:10]

        filename = f"{slug}-{digest}{extension}"

        path = staging / filename

        path.write_bytes(response.content)

        repository = os.getenv(
            "GITHUB_REPOSITORY",
            ""
        )

        branch = os.getenv(
            "GITHUB_REF_NAME",
            "main"
        )

        if repository:
            return (
                f"https://raw.githubusercontent.com/"
                f"{repository}/{branch}/"
                f"Kallyan%20Logo/{filename}"
            )

        return f"Kallyan%20Logo/{filename}"

    except Exception:
        return FALLBACK_LOGO


def create_playlist(channels, logo_map):

    now = datetime.now(
        timezone.utc
    ).strftime("%Y-%m-%d %H:%M UTC")

    total = len(channels) + 1

    output = [
        "#EXTM3U",
        "# Playlist-Name: KALLYAN IPTV",
        "# Developer: Kallyan Biswas",
        f"# Facebook: {FACEBOOK}",
        f"# Total-Channels: {total}",
        f"# Last-Updated: {now}",
        "",
        f'#EXTINF:-1 tvg-id="0001" tvg-name="KALLYAN TV" tvg-logo="{FALLBACK_LOGO}" group-title="All",KALLYAN TV',
        KALLYAN_VIDEO
    ]

    for index, channel in enumerate(
        channels,
        start=2
    ):

        channel_id = f"{index:04d}"

        name = channel["name"].replace('"', "'")
        group = channel["group"].replace('"', "'")

        logo = logo_map.get(
            channel["stream"],
            FALLBACK_LOGO
        )

        output.append(
            f'#EXTINF:-1 tvg-id="{channel_id}" '
            f'tvg-name="{name}" '
            f'tvg-logo="{logo}" '
            f'group-title="{group}",{name}'
        )

        output.append(channel["stream"])

    return "\n".join(output) + "\n"


def main():

    ROOT.joinpath("KALLYAN-IPTV").mkdir(
        parents=True,
        exist_ok=True
    )

    LOGO_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    last_run = ROOT / ".last_successful_build"

    if os.getenv("FORCE_BUILD") != "1":

        if last_run.exists():

            previous = float(
                last_run.read_text()
            )

            if time.time() - previous < INTERVAL:
                log("24-minute interval not reached")
                return

    log("Fetching main playlist...")

    source = fetch_playlist()

    channels = parse_playlist(source)

    channels = [
        channel for channel in channels
        if not is_blocked(channel)
    ]

    log(f"Checking {len(channels)} channels")

    working_urls = set()

    with ThreadPoolExecutor(
        max_workers=WORKERS
    ) as executor:

        futures = {
            executor.submit(
                check_channel,
                channel
            ): channel
            for channel in channels
        }

        for future in as_completed(futures):

            channel = futures[future]

            if future.result():
                working_urls.add(
                    channel["stream"]
                )

    working = []
    seen = set()

    for channel in channels:

        url = channel["stream"]

        if url in working_urls and url not in seen:

            working.append(channel)
            seen.add(url)

    if not working:
        raise RuntimeError(
            "No working channels. Previous output preserved."
        )

    log(f"Working channels: {len(working)}")

    staging = ROOT / ".logo-staging"

    shutil.rmtree(
        staging,
        ignore_errors=True
    )

    staging.mkdir()

    logo_map = {}

    for channel in working:

        logo_map[channel["stream"]] = download_logo(
            channel,
            staging
        )

    playlist = create_playlist(
        working,
        logo_map
    )

    temp = OUTPUT.with_suffix(".tmp")

    temp.write_text(
        playlist,
        encoding="utf-8"
    )

    backup = ROOT / ".logo-backup"

    shutil.rmtree(
        backup,
        ignore_errors=True
    )

    if LOGO_DIR.exists():
        LOGO_DIR.rename(backup)

    staging.rename(LOGO_DIR)

    shutil.rmtree(
        backup,
        ignore_errors=True
    )

    temp.replace(OUTPUT)

    last_run.write_text(
        str(time.time())
    )

    log("Playlist successfully generated!")
    log(f"Total channels: {len(working) + 1}")


if __name__ == "__main__":
    main()
