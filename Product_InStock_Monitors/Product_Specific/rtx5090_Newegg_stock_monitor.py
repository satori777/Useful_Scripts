"""RTX 5090 Newegg Stock Monitor.

This utility polls Newegg's RTX 5090 listings on a fixed interval and sends ntfy push
notifications for in-stock items priced at or below a configurable threshold.

Quick start:
1. Install dependencies (run once): pip install cloudscraper requests beautifulsoup4
2. Configure environment variables before launching the script:
   - NTFY_TOPIC (required) - ntfy topic name you subscribe to on your phone
   - NTFY_SERVER (optional) - ntfy base URL, defaults to https://ntfy.sh
   - NTFY_TITLE / NTFY_PRIORITY / NTFY_TAGS / NTFY_TOKEN (optional) - customise push metadata
   - PRICE_THRESHOLD (optional) - maximum acceptable price, defaults to 2099.00
   - CHECK_INTERVAL_SECONDS (optional) - polling frequency (>= 30 seconds)
   - NEWEGG_MAX_PAGES (optional) - number of result pages to scan
   - PUSH_DRY_RUN (set to 1) - log notifications without sending them
3. Start monitoring: python Useful_Scripts/rtx5090_Newegg_stock_monitor.py

Keep the console open to see status updates and hold Ctrl+C to stop.
"""
from __future__ import annotations

import os
import sys
import time
import re
import signal
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Optional

import cloudscraper
import requests
from bs4 import BeautifulSoup
from requests import Response
from requests.exceptions import RequestException

DEFAULT_SEARCH_URL = "https://www.newegg.com/p/pl?d=rtx+5090"
DEFAULT_PRICE_THRESHOLD = Decimal(os.getenv("PRICE_THRESHOLD", "2099.00"))
DEFAULT_CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL_SECONDS", "300"))
DEFAULT_MAX_PAGES = int(os.getenv("NEWEGG_MAX_PAGES", "2"))

PUSH_DRY_RUN = os.getenv("PUSH_DRY_RUN", "0").lower() in {"1", "true", "yes", "on"}
NTFY_SERVER = os.getenv("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
NTFY_TOPIC = os.getenv("NTFY_TOPIC")
NTFY_PRIORITY = os.getenv("NTFY_PRIORITY", "default")
NTFY_TITLE = os.getenv("NTFY_TITLE", "Newegg RTX 5090 alert")
NTFY_TAGS = os.getenv("NTFY_TAGS")
NTFY_TOKEN = os.getenv("NTFY_TOKEN")

ITEM_ID_PATTERN = re.compile(r"item_cell_([^_]+)")
COUNTDOWN_TEMPLATE = "Next check at {eta} (sleep {seconds}s) | Last: {summary}"

class GracefulExit(SystemExit):
    """Custom exception used for graceful shutdown."""

def parse_decimal(value: str) -> Optional[Decimal]:
    try:
        return Decimal(value)
    except (InvalidOperation, TypeError):
        return None

def build_scraper() -> cloudscraper.CloudScraper:
    return cloudscraper.create_scraper(browser={"browser": "chrome", "platform": "windows", "mobile": False})

def with_page(url: str, page: int) -> str:
    if page == 1:
        return url
    separator = "&" if "?" in url else "?"
    if "Page=" in url:
        return re.sub(r"Page=\d+", f"Page={page}", url)
    return f"{url}{separator}Page={page}"

def parse_price(price_node) -> Optional[Decimal]:
    if price_node is None:
        return None
    strong = price_node.select_one("strong")
    if not strong:
        return None
    main_digits = "".join(ch for ch in strong.get_text(strip=True) if ch.isdigit())
    if not main_digits:
        return None
    sup = price_node.select_one("sup")
    cents = "".join(ch for ch in (sup.get_text(strip=True) if sup else "00") if ch.isdigit())
    cents = (cents or "00")[:2].ljust(2, "0")
    return parse_decimal(f"{int(main_digits)}.{cents}")

def parse_item_id(raw_id: Optional[str]) -> Optional[str]:
    if not raw_id:
        return None
    match = ITEM_ID_PATTERN.search(raw_id)
    if match:
        return match.group(1)
    return raw_id

def is_in_stock(cell) -> bool:
    promo = cell.select_one(".item-promo")
    if promo and "OUT OF STOCK" in promo.get_text(strip=True).upper():
        return False
    button = cell.select_one(".item-operate .btn")
    if button:
        text = button.get_text(strip=True).upper()
        classes = button.get("class", [])
        if "DISABLED" in (cls.upper() for cls in classes):
            return False
        if any(flag in text for flag in ("OUT OF STOCK", "SOLD OUT", "AUTO-NOTIFY")):
            return False
        return "ADD TO CART" in text or "BUY NOW" in text
    return False

def is_gpu_listing(title: str) -> bool:
    lowered = title.lower()
    if "graphics card" not in lowered and "gpu" not in lowered:
        return False
    forbidden = ("desktop", "laptop", "barebone", "combo", "bundle")
    return not any(token in lowered for token in forbidden)

def parse_page(html: str) -> List[Dict[str, Optional[str]]]:
    soup = BeautifulSoup(html, "html.parser")
    cells = soup.select(".item-cell")
    listings: List[Dict[str, Optional[str]]] = []
    for cell in cells:
        title_el = cell.select_one(".item-title")
        if not title_el:
            continue
        title = title_el.get_text(strip=True)
        if not is_gpu_listing(title):
            continue
        price = parse_price(cell.select_one(".price-current"))
        link = title_el.get("href")
        item_id = parse_item_id(cell.get("id"))
        in_stock = is_in_stock(cell)
        listings.append(
            {
                "id": item_id,
                "title": title,
                "price": price,
                "url": link,
                "in_stock": in_stock,
            }
        )
    return listings

def fetch_listings(scraper: cloudscraper.CloudScraper, base_url: str, max_pages: int) -> List[Dict[str, Optional[str]]]:
    listings: List[Dict[str, Optional[str]]] = []
    for page in range(1, max_pages + 1):
        url = with_page(base_url, page)
        response: Response = scraper.get(url, timeout=30)
        response.raise_for_status()
        page_listings = parse_page(response.text)
        if not page_listings:
            break
        listings.extend(page_listings)
        if len(page_listings) < 20:
            break
    return listings

def format_price(price: Optional[Decimal]) -> str:
    return f"${price:,.2f}" if price is not None else "N/A"

def ensure_push_config() -> Dict[str, str]:
    topic = NTFY_TOPIC
    if not topic:
        raise RuntimeError('NTFY_TOPIC environment variable is required for push notifications')
    server = NTFY_SERVER.rstrip('/')
    priority = NTFY_PRIORITY
    title = NTFY_TITLE
    tags = NTFY_TAGS
    token = NTFY_TOKEN
    return {
        'server': server,
        'topic': topic,
        'priority': priority,
        'title': title,
        'tags': tags,
        'token': token,
    }

def send_push_notification(config: Dict[str, str], listing: Dict[str, Optional[str]], threshold: Decimal) -> None:
    server = config['server']
    topic = config['topic']
    url = f"{server}/{topic}"
    price_display = format_price(listing['price'])
    body = (
        f"Newegg RTX 5090 alert: {price_display} (<= ${threshold:,.2f})\n"
        f"{listing['title']}\n{listing['url']}"
    )
    headers = {
        'Title': config['title'],
        'Priority': config['priority'],
    }
    if config['tags']:
        headers['Tags'] = config['tags']
    token = config['token']
    if token:
        headers['Authorization'] = f"Bearer {token}"
    response = requests.post(url, data=body.encode('utf-8'), headers=headers, timeout=15)
    response.raise_for_status()
    print(f"    Push sent (status {response.status_code})")

def summarize(listings: List[Dict[str, Optional[str]]]) -> str:
    if not listings:
        return "no qualifying GPUs"
    parts = []
    for listing in listings[:2]:
        title = listing["title"]
        trimmed = (title[:47] + "...") if len(title) > 48 else title
        parts.append(f"{trimmed} @ {format_price(listing['price'])}")
    if len(listings) > 2:
        parts.append(f"+{len(listings) - 2} more")
    return "; ".join(parts)

def print_header(search_url: str, threshold: Decimal, interval: int, max_pages: int) -> None:
    print("RTX5090 Newegg Monitor")
    print(f"  Target price: <= ${threshold:,.2f}")
    print(f"  Search URL : {search_url}")
    print(f"  Pages to scan: {max_pages}")
    print(f"  Check interval: {interval} seconds\n")

def monitor() -> None:
    price_threshold = DEFAULT_PRICE_THRESHOLD
    check_interval = DEFAULT_CHECK_INTERVAL
    max_pages = DEFAULT_MAX_PAGES
    search_url = os.getenv("NEWEGG_SEARCH_URL", DEFAULT_SEARCH_URL)

    if check_interval < 30:
        print("Check interval too short; must be at least 30 seconds.")
        sys.exit(1)

    scraper = build_scraper()
    push_dry_run = PUSH_DRY_RUN
    push_config: Optional[Dict[str, str]] = None
    if push_dry_run:
        print("Push dry run enabled; alerts will only be logged.")
    else:
        try:
            push_config = ensure_push_config()
        except RuntimeError as exc:
            print("Push notification configuration missing; running in dry-run mode.")
            print(f"  Details: {exc}")
            push_dry_run = True
    print_header(search_url, price_threshold, check_interval, max_pages)
    if push_dry_run:
        print("Notifications: dry run (no push will be sent)")
        print()
    elif push_config is not None:
        print(f"Notifications: ntfy -> {push_config['server']}/{push_config['topic']}")
        print()

    alerted: Dict[str, Decimal] = {}
    last_summary = "waiting for first check"

    def handle_signal(signum, _frame):
        raise GracefulExit(f"Received signal {signum}")

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    while True:
        start = time.perf_counter()
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            listings = fetch_listings(scraper, search_url, max_pages)
        except GracefulExit:
            raise
        except RequestException as exc:
            last_summary = f"error: {exc}"[:80]
            print(f"[{timestamp}] Network error while fetching listings: {exc}")
            listings = []
        except Exception as exc:  # pylint: disable=broad-except
            last_summary = f"error: {exc}"[:80]
            print(f"[{timestamp}] Unexpected error: {exc}")
            listings = []

        qualifying: List[Dict[str, Optional[str]]] = [
            item
            for item in listings
            if item.get("in_stock") and item.get("price") is not None and item["price"] <= price_threshold
        ]

        if qualifying:
            print(f"[{timestamp}] Found {len(qualifying)} qualifying GPU(s):")
            for listing in qualifying:
                print(
                    f"  - {listing['title']} | {format_price(listing['price'])} | {listing['url']}"
                )
                item_id = listing.get("id") or listing["url"]
                last_price = alerted.get(item_id)
                current_price = listing.get("price")
                if current_price is not None and (last_price is None or current_price < last_price):
                    if push_dry_run:
                        print("    [dry-run] Push notification would be sent:")
                        target = f"{push_config['server']}/{push_config['topic']}" if push_config else "(not configured)"
                        print("       -> Target:", target)
                        print("       -> Message:", f"{listing['title']} @ {format_price(current_price)}")
                        alerted[item_id] = current_price
                    else:
                        try:
                            assert push_config is not None
                            send_push_notification(push_config, listing, price_threshold)
                            alerted[item_id] = current_price
                        except RequestException as exc:
                            print(f"    Failed to send push notification: {exc}")
        else:
            print(f"[{timestamp}] No RTX 5090 GPUs at or below ${price_threshold:,.2f}.")

        # prune alerts for items no longer under threshold
        active_ids = {listing.get("id") or listing["url"] for listing in qualifying}
        for item_id in list(alerted.keys()):
            if item_id not in active_ids:
                alerted.pop(item_id, None)

        last_summary = summarize(qualifying)
        elapsed = time.perf_counter() - start
        sleep_for = max(0, check_interval - int(elapsed))
        if sleep_for > 0:
            eta = datetime.now() + timedelta(seconds=sleep_for)
            line = COUNTDOWN_TEMPLATE.format(eta=eta.strftime("%Y-%m-%d %H:%M:%S"), seconds=sleep_for, summary=last_summary)
            print(line)
            time.sleep(sleep_for)

def main() -> None:
    try:
        monitor()
    except GracefulExit as exc:
        print(f"\nExiting: {exc}")
    except KeyboardInterrupt:
        print("\nMonitoring stopped by user.")

if __name__ == "__main__":
    main()
