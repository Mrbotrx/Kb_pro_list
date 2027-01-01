#!/usr/bin/env python3

# ============================================================
# KALLYAN IPTV V4
# Developer: Kallyan Biswas
# ONLY WORKING CHANNELS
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
# CONFIG
# ============================================================

ROOT = Path(__file__).resolve().parent

OUTPUT = ROOT / "KALLYAN-IPTV" / "palylist.m3u"

SPORTS_OUTPUT = ROOT / "KALLYAN-IPTV" / "Sports.m3u8"

LOGO_DIR = ROOT / "Kallyan Logo"

STAGING = ROOT / ".logo-staging"

BACKUP = ROOT / ".logo-backup"

LAST_RUN = ROOT / ".last_successful_build"

SOURCE_URL = os.getenv("SOURCE_M3U_URL", "")

REPOSITORY = os.getenv("GITHUB_REPOSITORY", "")

BRANCH = os.getenv("GITHUB_REF_NAME", "main")

FORCE_BUILD = os.getenv("FORCE_BUILD", "0")

INTERVAL = 24 * 60

CHANNEL_WORKERS = 48

LOGO_WORKERS = 24

TIMEOUT = 15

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
    "User-Agent": "Mozilla/5.0 KALLYAN-IPTV/4.0",
    "Accept": "*/*"
}


# ============================================================
# LOG
# ============================================================

def log(message):

    print(
        f"[KALLYAN IPTV] {message}",
        flush=True
    )


# ============================================================
# DIRECTORIES
# ============================================================

def setup():

    OUTPUT.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    LOGO_DIR.mkdir(
        parents=True,
        exist_ok=True
    )


# ============================================================
# INTERVAL
# ============================================================

def check_interval():

    if FORCE_BUILD.lower() in (
        "1", "true", "yes"
    ):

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
                f"Next build in {remaining} seconds"
            )

            return False

        return True

    except Exception:

        return True


# ============================================================
# FETCH SOURCE
# ============================================================

def fetch_source():

    if not SOURCE_URL:

        raise RuntimeError(
            "SOURCE_M3U_URL Secret Missing"
        )

    response = requests.get(
        SOURCE_URL,
        headers=HEADERS,
        timeout=40
    )

    response.raise_for_status()

    content = response.text.lstrip("\ufeff")

    if "#EXTM3U" not in content[:500]:

        raise RuntimeError(
            "Invalid M3U Playlist"
        )

    return content


# ============================================================
# PARSER
# ============================================================

def parse_playlist(content):

    channels = []

    current = None

    for line in content.splitlines():

        line = line.strip()

        if line.startswith("#EXTINF:"):

            current = line

            continue

        if not line or line.startswith("#"):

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
# FILTER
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

    if "ireentvlive.pages.dev/promo/master.m3u8" in url:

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

    return not (
        parsed.scheme in ("http", "https")
        and parsed.netloc
    )


# ============================================================
# STRICT WORKING CHECK
# ONLY WORKING CHANNELS
# ============================================================

def check_channel(channel):

    try:

        with requests.get(

            channel["stream"],

            headers={
                **HEADERS,
                "Range": "bytes=0-8191"
            },

            timeout=(8, TIMEOUT),

            stream=True,

            allow_redirects=True

        ) as response:

            if response.status_code not in (200, 206):

                return False

            parsed = urlparse(
                response.url
            )

            if parsed.scheme not in (
                "http",
                "https"
            ):

                return False

            if not parsed.netloc:

                return False

            data = next(
                response.iter_content(8192),
                b""
            )

            if not data:

                return False

            path = parsed.path.lower()

            content_type = response.headers.get(
                "Content-Type",
                ""
            ).lower()

            # HLS playlist validation
            if (
                path.endswith((".m3u8", ".m3u"))
                or "mpegurl" in content_type
            ):

                if b"#EXTM3U" not in data[:8192]:

                    return False

            # Reject HTML error pages
            if (
                "text/html" in content_type
                and not path.endswith((".m3u8", ".m3u"))
            ):

                return False

            return True

    except (
        requests.RequestException,
        ValueError,
        OSError
    ):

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
                f"{index + 2:04d}-"
                f"{slug or 'channel'}-"
                f"{digest}{extension}"
            )

            destination = STAGING / filename

            total = 0

            with destination.open("wb") as file:

                for chunk in response.iter_content(16384):

                    if not chunk:

                        continue

                    total += len(chunk)

                    if total > MAX_LOGO_SIZE:

                        raise ValueError(
                            "Logo too large"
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

    except Exception:

        log(
            f"Logo fallback: {channel['name']}"
        )

        return index, FALLBACK_LOGO


# ============================================================
# CHANNEL NAME
# ============================================================

def prepare_names(channels):

    counts = Counter(
        channel["name"].strip().casefold()
        for channel in channels
    )

    numbers = defaultdict(int)

    result = []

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
                f"{original} {BRANDING}"
            )

        result.append(name)

    return result


# ============================================================
# SPORTS DETECTOR
# ============================================================

SPORTS_KEYWORDS = [

    "sports",
    "sport",
    "tsports",
    "t sports",
    "star sports",
    "sony sports",
    "ten sports",
    "ptv sports",
    "willow",
    "espn",
    "cricket",
    "football",
    "fifa",
    "wwe",
    "tennis",
    "match",
    "bein",
    "astro super sport"

]


def is_sports_channel(channel):

    name = channel["name"].casefold()

    group = channel["group"].casefold()

    text = f"{name} {group}"

    return any(
        keyword in text
        for keyword in SPORTS_KEYWORDS
    )


# ============================================================
# M3U ENTRY
# ============================================================

def create_channel_entry(
    channel,
    channel_id,
    name,
    logo
):

    safe_name = (
        name.replace('"', "'")
        .replace("\n", " ")
        .strip()
    )

    group = (
        channel["group"]
        .replace('"', "'")
        .replace("\n", " ")
        .strip()
    )

    return [

        f'#EXTINF:-1 '
        f'tvg-id="{channel_id}" '
        f'tvg-name="{safe_name}" '
        f'tvg-logo="{logo}" '
        f'group-title="{group}",{safe_name}',

        channel["stream"]

    ]


# ============================================================
# MAIN PLAYLIST
# ============================================================

def create_main_playlist(channels, logo_map):

    names = prepare_names(channels)

    now = datetime.now(
        timezone.utc
    ).strftime("%Y-%m-%d %H:%M:%S UTC")

    total = len(channels) + 1

    output = [

        "#EXTM3U",

        "# Playlist-Name: KALLYAN IPTV",

        "# Developer: Kallyan Biswas",

        f"# Facebook: {FACEBOOK}",

        f"# Total-Channels: {total}",

        f"# Last-Updated: {now}",

        ""

    ]

    output.extend([

        f'#EXTINF:-1 tvg-id="0001" '
        f'tvg-name="KALLYAN TV {BRANDING}" '
        f'tvg-logo="{FALLBACK_LOGO}" '
        f'group-title="All",KALLYAN TV {BRANDING}',

        KALLYAN_VIDEO

    ])

    for index, channel in enumerate(
        channels,
        start=2
    ):

        logo = logo_map.get(
            index - 2,
            FALLBACK_LOGO
        )

        output.extend(
            create_channel_entry(
                channel,
                f"{index:04d}",
                names[index - 2],
                logo
            )
        )

    return "\n".join(output) + "\n"


# ============================================================
# SPORTS PLAYLIST
# ============================================================

def create_sports_playlist(channels, logo_map):

    sports = [
        channel
        for channel in channels
        if is_sports_channel(channel)
    ]

    names = prepare_names(sports)

    now = datetime.now(
        timezone.utc
    ).strftime("%Y-%m-%d %H:%M:%S UTC")

    output = [

        "#EXTM3U",

        "# Playlist-Name: KALLYAN SPORTS",

        "# Developer: Kallyan Biswas",

        f"# Facebook: {FACEBOOK}",

        f"# Total-Channels: {len(sports)}",

        f"# Last-Updated: {now}",

        ""

    ]

    for index, channel in enumerate(sports):

        main_index = next(
            i
            for i, item in enumerate(channels)
            if item is channel
        )

        logo = logo_map.get(
            main_index,
            FALLBACK_LOGO
        )

        output.extend(
            create_channel_entry(
                channel,
                f"{index + 1:04d}",
                names[index],
                logo
            )
        )

    return "\n".join(output) + "\n", len(sports)


# ============================================================
# SAFE LOGO REPLACEMENT
# ============================================================

def replace_logo_folder():

    shutil.rmtree(
        BACKUP,
        ignore_errors=True
    )

    if LOGO_DIR.exists():

        LOGO_DIR.rename(BACKUP)

    try:

        STAGING.rename(LOGO_DIR)

    except Exception:

        if BACKUP.exists():

            BACKUP.rename(LOGO_DIR)

        raise

    shutil.rmtree(
        BACKUP,
        ignore_errors=True
    )


# ============================================================
# ATOMIC OUTPUT WRITER
# ============================================================

def write_temp(path, content):

    temp = path.with_name(
        path.name + ".tmp"
    )

    temp.write_text(
        content,
        encoding="utf-8"
    )

    return temp


# ============================================================
# MAIN
# ============================================================

def main():

    setup()

    if not check_interval():

        log("Build skipped")

        return

    log("Starting KALLYAN IPTV V4")

    # FETCH
    source = fetch_source()

    # PARSE
    channels = parse_playlist(source)

    log(
        f"Source channels: {len(channels)}"
    )

    # FILTER
    candidates = [
        channel
        for channel in channels
        if not is_blocked(channel)
    ]

    log(
        f"Filtered channels: {len(candidates)}"
    )

    # WORKING CHECK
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

    # SAFETY
    if not working:

        raise RuntimeError(
            "No working channels. Previous outputs preserved."
        )

    # FRESH LOGO DIRECTORY
    shutil.rmtree(
        STAGING,
        ignore_errors=True
    )

    STAGING.mkdir(
        parents=True,
        exist_ok=True
    )

    # DOWNLOAD LOGOS
    logo_map = {}

    log("Downloading fresh logos...")

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=LOGO_WORKERS
    ) as executor:

        results = executor.map(
            download_logo,
            enumerate(working)
        )

        for index, logo in results:

            logo_map[index] = logo

    # GENERATE MAIN PLAYLIST
    main_playlist = create_main_playlist(
        working,
        logo_map
    )

    # GENERATE SPORTS PLAYLIST
    sports_playlist, sports_count = create_sports_playlist(
        working,
        logo_map
    )

    # PREPARE TEMP FILES
    main_temp = write_temp(
        OUTPUT,
        main_playlist
    )

    sports_temp = write_temp(
        SPORTS_OUTPUT,
        sports_playlist
    )

    # REPLACE LOGOS
    replace_logo_folder()

    # PUBLISH OUTPUTS
    main_temp.replace(OUTPUT)

    sports_temp.replace(SPORTS_OUTPUT)

    # SUCCESS TIMESTAMP
    LAST_RUN.write_text(
        str(time.time()),
        encoding="utf-8"
    )

    # REPORT
    log("==============================")

    log("BUILD SUCCESSFUL")

    log(
        f"Main Channels: {len(working) + 1}"
    )

    log(
        f"Sports Channels: {sports_count}"
    )

    log(
        f"Logo Files: {len(list(LOGO_DIR.iterdir()))}"
    )

    log(
        f"Main Output: {OUTPUT}"
    )

    log(
        f"Sports Output: {SPORTS_OUTPUT}"
    )

    log("==============================")


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":

    try:

        main()

    except Exception as error:

        log(
            f"BUILD FAILED: {error}"
        )

        raise
