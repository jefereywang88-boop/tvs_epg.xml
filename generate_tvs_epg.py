from datetime import date, datetime, timedelta
import re
import time
from urllib.parse import parse_qs, urljoin, urlparse
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import requests

# Update CHANNEL_ID and CHANNEL_NAME to match what Tvlok searches/shows
CHANNEL_ID = "TVS"
CHANNEL_NAME = "TVS"
SOURCE_URL = "https://www.ontvtonight.com/ca/guide/listings/channel/69029782/tvs-guangdong.html"
TZ = ZoneInfo("America/Vancouver")
REQUEST_DELAY_SEC = 1.0
OUTPUT_FILE = "tvs_epg.xml"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}


def parse_start_time(base_date: date, time_text: str, tz: ZoneInfo) -> datetime:
    cleaned = re.sub(r"\s+", " ", time_text.strip().lower())
    parsed = datetime.strptime(cleaned, "%I:%M %p")
    return datetime(
        base_date.year,
        base_date.month,
        base_date.day,
        parsed.hour,
        parsed.minute,
        tzinfo=tz,
    )


def format_xmltv_dt(dt: datetime) -> str:
    return dt.strftime("%Y%m%d%H%M%S")


def fetch_soup(session: requests.Session, url: str) -> BeautifulSoup:
    resp = session.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def discover_day_urls(soup: BeautifulSoup, base_url: str, tz: ZoneInfo) -> dict[date, str]:
    today_local = datetime.now(tz).date()
    day_urls: dict[date, str] = {today_local: base_url}

    for a_tag in soup.find_all("a", href=True):
        full_url = urljoin(base_url, a_tag["href"])
        parsed = urlparse(full_url)
        dt_values = parse_qs(parsed.query).get("dt")
        if dt_values:
            try:
                target_date = date.fromisoformat(dt_values[0])
                day_urls[target_date] = f"{base_url}?dt={target_date.isoformat()}"
                continue
            except ValueError:
                pass

        label = re.sub(r"\s+", " ", a_tag.get_text(" ", strip=True))
        try:
            parsed_label_date = datetime.strptime(label, "%A %d %B %Y").date()
            day_urls[parsed_label_date] = full_url
        except ValueError:
            continue

    if len(day_urls) == 1:
        for offset in range(1, 7):
            d = today_local + timedelta(days=offset)
            day_urls[d] = f"{base_url}?dt={d.isoformat()}"

    return dict(sorted(day_urls.items()))


def parse_schedule_table(
    soup: BeautifulSoup, schedule_date: date, tz: ZoneInfo
) -> list[tuple[datetime, datetime, str]]:
    raw_slots: list[tuple[datetime, str]] = []
    for row in soup.select("table tr"):
        cells = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]
        if len(cells) < 2:
            continue
        time_str, title = cells[0], cells[1]
        if not re.match(r"^\d{1,2}:\d{2}\s*[ap]m$", time_str.strip(), re.I):
            continue
        if not title:
            continue
        raw_slots.append((parse_start_time(schedule_date, time_str, tz), title))

    raw_slots.sort(key=lambda item: item[0])
    result: list[tuple[datetime, datetime, str]] = []
    for idx, (start_dt, title) in enumerate(raw_slots):
        if idx + 1 < len(raw_slots) and raw_slots[idx + 1][0] > start_dt:
            stop_dt = raw_slots[idx + 1][0]
        else:
            stop_dt = start_dt + timedelta(minutes=30)
        result.append((start_dt, stop_dt, title))
    return result


def fetch_tvs_slots(session: requests.Session) -> list[tuple[datetime, datetime, str]]:
    first_soup = fetch_soup(session, SOURCE_URL)
    day_urls = discover_day_urls(first_soup, SOURCE_URL, TZ)
    today_local = datetime.now(TZ).date()
    all_slots: list[tuple[datetime, datetime, str]] = []

    for idx, (target_date, url) in enumerate(day_urls.items()):
        if target_date < today_local - timedelta(days=1):
            continue

        if idx == 0 and url == SOURCE_URL:
            soup = first_soup
        else:
            time.sleep(REQUEST_DELAY_SEC)
            try:
                soup = fetch_soup(session, url)
            except requests.RequestException as exc:
                print(f"Warning: failed fetching {url}: {exc}")
                continue

        all_slots.extend(parse_schedule_table(soup, target_date, TZ))

    deduped = {slot[0]: slot for slot in all_slots}
    return sorted(deduped.values(), key=lambda item: item[0])


def build_xmltv(slots: list[tuple[datetime, datetime, str]]) -> ET.ElementTree:
    tv = ET.Element(
        "tv",
        {
            "generator-info-name": "TVS-Standalone-EPG",
            "source-info-url": SOURCE_URL,
        },
    )

    channel_el = ET.SubElement(tv, "channel", {"id": CHANNEL_ID})
    dn_el = ET.SubElement(channel_el, "display-name")
    dn_el.text = CHANNEL_NAME

    for start_dt, stop_dt, title in slots:
        prog_el = ET.SubElement(
            tv,
            "programme",
            {
                "start": format_xmltv_dt(start_dt),
                "stop": format_xmltv_dt(stop_dt),
                "channel": CHANNEL_ID,
            },
        )
        title_lang = "zh" if re.search(r"[\u4e00-\u9fff]", title) else "en"
        title_el = ET.SubElement(prog_el, "title", {"lang": title_lang})
        title_el.text = title

    return ET.ElementTree(tv)


def main():
    with requests.Session() as session:
        slots = fetch_tvs_slots(session)

    if not slots:
        raise RuntimeError("No schedule rows parsed for TVS.")

    tree = build_xmltv(slots)
    ET.indent(tree, space="  ")
    tree.write(OUTPUT_FILE, encoding="utf-8", xml_declaration=True)
    print(f"Wrote {len(slots)} programmes to {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
