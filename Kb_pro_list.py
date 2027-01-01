#!/usr/bin/env python3

# ============================================================
# KALLYAN IPTV AUTO PLAYLIST BUILDER
# Developer: Kallyan Biswas
# Project: Kb_pro_list
# Version: 3.0
# ============================================================

import os
import re
import time
import shutil
import hashlib
import requests
import concurrent.futures

from pathlib import Path
from collections import Counter, defaultdict
from urllib.parse import urlparse, unquote
from datetime import datetime, timezone


# ============================================================
# CONFIGURATION
# ============================================================

ROOT = Path(__file__).resolve().parent

OUTPUT = ROOT / "KALLYAN-IPTV" / "palylist.m3u"

LOGO_DIR = ROOT / "Kallyan Logo"

STAGING = ROOT / ".KALLYAN-LOGO-NEW"

BACKUP = ROOT / ".KALLYAN-LOGO-OLD"

LAST_RUN = ROOT / ".last_successful_build"

SOURCE_URL = os.getenv("SOURCE_M3U_URL", "")

REPOSITORY = os.getenv("GITHUB_REPOSITORY", "")

BRANCH = os.getenv("GITHUB_REF_NAME", "main")

FORCE_BUILD = os.getenv("FORCE_BUILD", "0")

INTERVAL = 24 * 60

CHANNEL_WORKERS = 48

LOGO_WORKERS = 24

TIMEOUT = 10

MAX_LOGO_SIZE = 4 * 1024 * 1024

BRANDING = "🇧🇩KB"

FACEBOOK = "https://www.facebook.com/kallyan.biswas.28"

FALLBACK_LOGO = (
    "https://raw.githubusercontent.com/Mrbotrx/Mrbotrx/"
    "refs/heads/main/IPTV_LINKS_LOGO.jpg"
)

KALLYAN_VIDEO = (
    "https://github.com/Mrbotrx/Mrbotrx/raw/refs/heads/main/"
    "IPTV_LINKS_VIDEO.mp4"
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 KALLYAN-IPTV/3.0",
    "Accept": "*/*"
}


# ============================================================
# LOGGING
# ============================================================

def log(message):

    print(
        f"[KALLYAN IPTV] {message}",
        flush=True
    )


# ============================================================
# DIRECTORY SETUP
# ============================================================

def setup_directories():

    OUTPUT.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    LOGO_DIR.mkdir(
        parents=True,
        exist_ok=True
    )


# ============================================================
# BUILD INTERVAL
# ============================================================

def check_interval():

    if FORCE_BUILD.lower() in (
        "1", "true", "yes"
    ):

        log("Manual Build: Force enabled")

        return True

    if not LAST_RUN.exists():

        return True

    try:

        previous = float(
            LAST_RUN.read_text().strip()
        )

        elapsed = time.time() - previous

        if elapsed < INTERVAL:

            remaining = int(
                INTERVAL - elapsed
            )

            log(
                f"Waiting interval: {remaining} seconds"
            )

            return False

        return True

    except Exception:

        return True


# ============================================================
# DOWNLOAD MAIN PLAYLIST
# ============================================================

def fetch_source():

    if not SOURCE_URL:

        raise RuntimeError(
            "SOURCE_M3U_URL Secret missing!"
        )

    log("Downloading Main API...")

    response = requests.get(
        SOURCE_URL,
        headers=HEADERS,
        timeout=40
    )

    response.raise_for_status()

    content = response.text.lstrip("\ufeff")

    if "#EXTM3U" not in content[:500]:

        raise RuntimeError(
            "Invalid M3U source!"
        )

    return content


# ============================================================
# M3U PARSER
# ============================================================

def parse_playlist(content):

    channels = []

    current = None

    for line in content.splitlines():

        line = line.strip()

        if line.startswith("#EXTINF:"):

            current = line

            continue

        if not line:

            continue

        if line.startswith("#"):

            continue

        if current is None:

            continue

        attributes = dict(
            re.findall(
                r'([\w-]+)\s*=\s*"([^"]*)"',
                current
            )
        )

        display_name = (
            current.split(",", 1)[1].strip()
            if "," in current
            else ""
        )

        name = (
            attributes.get("tvg-name")
            or display_name
            or "Unknown Channel"
        ).strip()

        group = (
            attributes.get("group-title")
            or "All"
        ).strip()

        logo = attributes.get(
            "tvg-logo",
            ""
        ).strip()

        channels.append({

            "name": name,

            "group": group or "All",

            "logo": logo,

            "stream": line

        })

        current = None

    return channels


# ============================================================
# PROMO / ADS / COOKIE FILTER
# ============================================================

PROMO_WORDS = [

    "promo",

    "promotion",

    "advertisement",

    "advert",

    "sponsor",

    "commercial"

]

BLOCKED_URL_WORDS = [

    "edge-cache",

    "edge_cache",

    "cookie=",

    "/cookie/",

    "cookies=",

    "token_cookie"

]


def is_blocked(channel):

    name = channel["name"].lower()

    url = unquote(
        channel["stream"].lower()
    )

    if name.strip() == "ireentv promo":

        return True

    if (
        "ireentvlive.pages.dev/promo/master.m3u8"
        in url
    ):

        return True

    if any(
        word in name
        for word in PROMO_WORDS
    ):

        return True

    if any(
        word in url
        for word in BLOCKED_URL_WORDS
    ):

        return True

    parsed = urlparse(
        channel["stream"]
    )

    if parsed.scheme not in (
        "http",
        "https"
    ):

        return True

    if not parsed.netloc:

        return True

    return False


# ============================================================
# WORKING CHANNEL CHECK
# ============================================================

def check_channel(channel):

    try:

        with requests.get(

            channel["stream"],

            headers={
                **HEADERS,
                "Range": "bytes=0-8191"
            },

            timeout=(5, TIMEOUT),

            stream=True,

            allow_redirects=True

        ) as response:

            if response.status_code not in (
                200,
                206
            ):

                return False

            data = next(
                response.iter_content(8192),
                b""
            )

            if not data:

                return False

            path = urlparse(
                response.url
            ).path.lower()

            content_type = response.headers.get(
                "Content-Type",
                ""
            ).lower()

            if (
                path.endswith((".m3u8", ".m3u"))
                or "mpegurl" in content_type
            ):

                if b"#EXTM3U" not in data[:8192]:

                    return False

            return True

    except requests.RequestException:

        return False


# ============================================================
# LOGO DOWNLOAD
# ============================================================

def download_logo(item):

    index, channel = item

    logo = channel["logo"]

    if not logo.startswith((
        "http://",
        "https://"
    )):

        return index, FALLBACK_LOGO

    try:

        with requests.get(

            logo,

            headers=HEADERS,

            timeout=(5, 15),

            stream=True

        ) as response:

            if response.status_code != 200:

                return index, FALLBACK_LOGO

            content_type = response.headers.get(
                "Content-Type",
                ""
            ).lower()

            if not content_type.startswith("image/"):

                return index, FALLBACK_LOGO

            extension = Path(
                urlparse(response.url).path
            ).suffix.lower()

            if extension not in (
                ".jpg",
                ".jpeg",
                ".png",
                ".webp",
                ".gif"
            ):

                extension = ".jpg"

            slug = re.sub(

                r"[^a-z0-9]+",

                "-",

                channel["name"].lower()

            ).strip("-")[:40]

            digest = hashlib.sha256(

                f"{index}-{logo}".encode()

            ).hexdigest()[:10]

            filename = (
                f"{index + 1:04d}-"
                f"{slug or 'channel'}-"
                f"{digest}{extension}"
            )

            destination = STAGING / filename

            total = 0

            with destination.open("wb") as file:

                for chunk in response.iter_content(
                    16384
                ):

                    if not chunk:

                        continue

                    total += len(chunk)

                    if total > MAX_LOGO_SIZE:

                        raise ValueError(
                            "Logo size exceeded"
                        )

                    file.write(chunk)

            if total < 100:

                destination.unlink(
                    missing_ok=True
                )

                return index, FALLBACK_LOGO

            logo_url = (

                f"https://raw.githubusercontent.com/"
                f"{REPOSITORY}/{BRANCH}/"
                f"Kallyan%20Logo/{filename}"

            )

            return index, logo_url

    except Exception as error:

        log(
            f"Logo fallback: {channel['name']} - {error}"
        )

        return index, FALLBACK_LOGO


# ============================================================
# DUPLICATE NAME SYSTEM
# ============================================================

def prepare_names(channels):

    counts = Counter(

        channel["name"].strip().casefold()

        for channel in channels

    )

    numbers = defaultdict(int)

    names = []

    for channel in channels:

        original = channel["name"].strip()

        key = original.casefold()

        if counts[key] > 1:

            numbers[key] += 1

            name = (
                f"{original} "
                f"{numbers[key]:02d} "
                f"{BRANDING}"
            )

        else:

            name = (
                f"{original} "
                f"{BRANDING}"
            )

        names.append(name)

    return names


# ============================================================
# M3U GENERATOR
# ============================================================

def create_playlist(channels, logo_map):

    now = datetime.now(
        timezone.utc
    ).strftime("%Y-%m-%d %H:%M:%S UTC")

    names = prepare_names(channels)

    total = len(channels) + 1

    output = [

        "#EXTM3U",

        "# Playlist-Name: KALLYAN IPTV",

        "# Developer: Kallyan Biswas",

        f"# Facebook: {FACEBOOK}",

        f"# Total-Channels: {total}",

        f"# Last-Updated: {now}",

        "",

        f'#EXTINF:-1 tvg-id="0001" '
        f'tvg-name="KALLYAN TV {BRANDING}" '
        f'tvg-logo="{FALLBACK_LOGO}" '
        f'group-title="All",KALLYAN TV {BRANDING}',

        KALLYAN_VIDEO

    ]

    for index, channel in enumerate(
        channels,
        start=2
    ):

        channel_id = f"{index:04d}"

        name = names[index - 2]

        safe_name = name.replace(
            '"',
            "'"
        ).replace("\n", " ")

        group = channel["group"].replace(
            '"',
            "'"
        ).replace("\n", " ")

        logo = logo_map.get(
            index - 2,
            FALLBACK_LOGO
        )

        output.append(

            f'#EXTINF:-1 '
            f'tvg-id="{channel_id}" '
            f'tvg-name="{safe_name}" '
            f'tvg-logo="{logo}" '
            f'group-title="{group}",{safe_name}'

        )

        output.append(
            channel["stream"]
        )

    return "\n".join(output) + "\n"


# ============================================================
# SAFE LOGO REPLACEMENT
# ============================================================

def replace_logo_folder():

    log("Replacing old logo folder...")

    # Remove previous temporary backup.
    shutil.rmtree(
        BACKUP,
        ignore_errors=True
    )

    # Keep old folder temporarily for rollback.
    if LOGO_DIR.exists():

        LOGO_DIR.rename(BACKUP)

    try:

        STAGING.rename(LOGO_DIR)

        log("Old logos replaced successfully!")

    except Exception:

        if BACKUP.exists():

            if LOGO_DIR.exists():

                shutil.rmtree(LOGO_DIR)

            BACKUP.rename(LOGO_DIR)

        raise

    # Delete all old logos permanently.
    shutil.rmtree(
        BACKUP,
        ignore_errors=True
    )

    log("Previous logo files deleted!")


# ============================================================
# MAIN ENGINE
# ============================================================

def main():

    setup_directories()

    if not check_interval():

        log("Build skipped by interval system")

        return

    log("Starting KALLYAN IPTV Builder")

    # 1. Fetch API.
    content = fetch_source()

    # 2. Parse.
    channels = parse_playlist(content)

    log(
        f"Source channels: {len(channels)}"
    )

    # 3. Filter.
    candidates = [

        channel

        for channel in channels

        if not is_blocked(channel)

    ]

    log(
        f"After filtering: {len(candidates)}"
    )

    # 4. Check working channels.
    working = []

    log("Checking working channels...")

    with concurrent.futures.ThreadPoolExecutor(

        max_workers=CHANNEL_WORKERS

    ) as executor:

        results = executor.map(
            check_channel,
            candidates
        )

        for channel, status in zip(
            candidates,
            results
        ):

            if status:

                working.append(channel)

    log(
        f"Working channels: {len(working)}"
    )

    if not working:

        raise RuntimeError(
            "No working channels. Previous output preserved."
        )

    # 5. Prepare completely fresh logo folder.
    shutil.rmtree(
        STAGING,
        ignore_errors=True
    )

    STAGING.mkdir(
        parents=True,
        exist_ok=True
    )

    # 6. Download new logos.
    logo_map = {}

    log("Downloading NEW channel logos...")

    with concurrent.futures.ThreadPoolExecutor(

        max_workers=LOGO_WORKERS

    ) as executor:

        results = executor.map(

            download_logo,

            enumerate(working)

        )

        for index, logo_url in results:

            logo_map[index] = logo_url

    log(
        f"Logo processed: {len(logo_map)}"
    )

    # 7. Generate playlist.
    playlist = create_playlist(
        working,
        logo_map
    )

    temp_output = OUTPUT.with_suffix(
        ".tmp"
    )

    temp_output.write_text(
        playlist,
        encoding="utf-8"
    )

    # 8. Replace old logos.
    replace_logo_folder()

    # 9. Publish playlist.
    temp_output.replace(OUTPUT)

    # 10. Record successful build.
    LAST_RUN.write_text(
        str(time.time()),
        encoding="utf-8"
    )

    log("================================")

    log("KALLYAN IPTV BUILD SUCCESSFUL")

    log(
        f"Total Channels: {len(working) + 1}"
    )

    log(
        f"New Logo Files: {len(list(LOGO_DIR.iterdir()))}"
    )

    log(
        f"Output: {OUTPUT}"
    )

    log("================================")


# ============================================================
# RUN
# ============================================================

if __name__ == "__main__":

    try:

        main()

    except Exception as error:

        log(
            f"BUILD FAILED: {error}"
        )

        raise
