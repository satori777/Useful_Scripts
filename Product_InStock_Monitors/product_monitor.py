"""Generic product availability monitor with ntfy push notifications.

This module polls an arbitrary product listing page at a fixed interval and
emits push notifications via ntfy whenever qualifying offers are detected.
See the accompanying README for full configuration details.
"""
from __future__ import annotations

import os
import re
import signal
import sys
import time
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

import cloudscraper
import requests
from bs4 import BeautifulSoup
from requests import Response
from requests.exceptions import RequestException

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

REQUIRED_SELECTORS = ["TARGET_URL", "ITEM_SELECTOR", "TITLE_SELECTOR", "PRICE_SELECTOR"]
NEGATIVE_KEYWORD_FALLBACK = "out of stock|sold out|notify|pre-order|coming soon"
COUNTDOWN_TEMPLATE = "Next check at {eta} (sleep {seconds}s) | Last: {summary}"


class GracefulExit(SystemExit):
    """Raised to trigger a graceful shutdown."""


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def parse_decimal(value: Optional[str]) -> Optional[Decimal]:
    if not value:
        return None
    try:
        return Decimal(value)
    except (InvalidOperation, TypeError):
        return None


def parse_price_from_text(text: str, pattern: re.Pattern[str]) -> Optional[Decimal]:
    match = pattern.search(text)
    if not match:
        return None
    digits = match.group(0)
    cleaned = digits.replace(",", "").strip()
    if cleaned.count(".") > 1:
        parts = cleaned.split(".")
        cleaned = parts[0] + "." + "".join(parts[1:])
    cleaned = re.sub(r"[^0-9.]+", "", cleaned)
    return parse_decimal(cleaned)


def build_scraper(user_agent: str) -> cloudscraper.CloudScraper:
    scraper = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "mobile": False}
    )
    scraper.headers.update({"User-Agent": user_agent})
    return scraper


def with_page(url: str, page: int) -> str:
    if page == 1:
        return url
    if "{page}" in url:
        return url.replace("{page}", str(page))
    pattern = re.compile(r"(page=)(\\d+)", re.IGNORECASE)
    if pattern.search(url):
        return pattern.sub(lambda m: f"{m.group(1)}{page}", url, count=1)
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}page={page}"


def load_settings() -> Dict[str, Any]:
    missing = [name for name in REQUIRED_SELECTORS if not os.getenv(name)]
    if missing:
        raise RuntimeError(
            "Missing required environment variables: " + ", ".join(missing)
        )

    price_threshold = parse_decimal(os.getenv("PRICE_THRESHOLD"))
    settings: Dict[str, Any] = {
        "product_name": os.getenv("PRODUCT_NAME", "target product"),
        "target_url": os.getenv("TARGET_URL").strip(),
        "item_selector": os.getenv("ITEM_SELECTOR"),
        "title_selector": os.getenv("TITLE_SELECTOR"),
        "price_selector": os.getenv("PRICE_SELECTOR"),
        "url_selector": os.getenv("URL_SELECTOR"),
        "url_attribute": os.getenv("URL_ATTRIBUTE", "href"),
        "price_pattern": re.compile(os.getenv("PRICE_PATTERN", r"[0-9][0-9,\.\s]*")),
        "price_threshold": price_threshold,
        "require_in_stock": env_bool("REQUIRE_IN_STOCK", True),
        "include_without_price": env_bool("INCLUDE_LISTINGS_WITHOUT_PRICE", False),
        "in_stock_selector": os.getenv("IN_STOCK_SELECTOR"),
        "in_stock_keywords": [
            kw.strip()
            for kw in os.getenv("IN_STOCK_KEYWORDS", "").split("|")
            if kw.strip()
        ],
        "out_of_stock_keywords": [
            kw.strip()
            for kw in os.getenv("OUT_OF_STOCK_KEYWORDS", NEGATIVE_KEYWORD_FALLBACK).split("|")
            if kw.strip()
        ],
        "check_interval": int(os.getenv("CHECK_INTERVAL_SECONDS", "300")),
        "max_pages": int(os.getenv("MAX_PAGES", "1")),
        "http_timeout": int(os.getenv("HTTP_TIMEOUT_SECONDS", "20")),
        "user_agent": os.getenv("HTTP_USER_AGENT", DEFAULT_USER_AGENT),
        "push_dry_run": env_bool("PUSH_DRY_RUN", False),
        "ntfy_server": os.getenv("NTFY_SERVER", "https://ntfy.sh").rstrip("/"),
        "ntfy_topic": os.getenv("NTFY_TOPIC"),
        "ntfy_priority": os.getenv("NTFY_PRIORITY", "default"),
        "ntfy_title": os.getenv("NTFY_TITLE", "Availability alert"),
        "ntfy_tags": os.getenv("NTFY_TAGS"),
        "ntfy_token": os.getenv("NTFY_TOKEN"),
        "summary_limit": int(os.getenv("SUMMARY_LIMIT", "2")),
    }

    if settings["check_interval"] < 30:
        raise RuntimeError("CHECK_INTERVAL_SECONDS must be at least 30 seconds")

    if not settings["ntfy_topic"] and not settings["push_dry_run"]:
        raise RuntimeError(
            "NTFY_TOPIC is required when PUSH_DRY_RUN is disabled (set PUSH_DRY_RUN=1 to test)"
        )

    return settings


def ensure_push_config(settings: Dict[str, Any]) -> Dict[str, str]:
    topic = settings["ntfy_topic"]
    if not topic:
        raise RuntimeError("NTFY_TOPIC environment variable is required for push notifications")
    return {
        "server": settings["ntfy_server"],
        "topic": topic,
        "priority": settings["ntfy_priority"],
        "title": settings["ntfy_title"],
        "tags": settings["ntfy_tags"],
        "token": settings["ntfy_token"],
    }


def send_push_notification(
    push_config: Dict[str, str],
    settings: Dict[str, Any],
    listing: Dict[str, Optional[str]],
) -> None:
    server = push_config["server"]
    topic = push_config["topic"]
    url = f"{server}/{topic}"
    price_display = format_price(listing.get("price"))
    threshold = settings.get("price_threshold")
    threshold_text = (
        f" (<= {format_price(threshold)})" if threshold is not None else ""
    )
    lines = [
        f"{settings['product_name']} alert: {price_display}{threshold_text}",
        listing.get("title") or "Unnamed listing",
    ]
    listing_url = listing.get("url") or ""
    if listing_url:
        lines.append(listing_url)
    body = "\n".join(lines)

    headers = {
        "Title": push_config["title"],
        "Priority": push_config["priority"],
    }
    if push_config["tags"]:
        headers["Tags"] = push_config["tags"]
    if push_config["token"]:
        headers["Authorization"] = f"Bearer {push_config['token']}"

    response = requests.post(url, data=body.encode("utf-8"), headers=headers, timeout=15)
    response.raise_for_status()
    print(f"    Push sent (status {response.status_code})")


def format_price(price: Optional[Decimal]) -> str:
    if price is None:
        return "N/A"
    return f"${price:,.2f}"


def is_in_stock(node, settings: Dict[str, Any]) -> bool:
    text_sources: List[str] = []
    selector = settings["in_stock_selector"]
    if selector:
        selected = node.select_one(selector)
        if selected:
            text_sources.append(selected.get_text(" ", strip=True))
    if not text_sources:
        text_sources.append(node.get_text(" ", strip=True))
    combined = " ".join(text_sources)
    upper = combined.upper()

    for keyword in settings["out_of_stock_keywords"]:
        if keyword.upper() in upper:
            return False
    positives = settings["in_stock_keywords"]
    if positives:
        return any(keyword.upper() in upper for keyword in positives)
    return True


def parse_page(html: str, settings: Dict[str, Any]) -> List[Dict[str, Optional[str]]]:
    soup = BeautifulSoup(html, "html.parser")
    nodes = soup.select(settings["item_selector"])
    listings: List[Dict[str, Optional[str]]] = []
    for node in nodes:
        title_el = node.select_one(settings["title_selector"])
        if not title_el:
            continue
        title = title_el.get_text(" ", strip=True)
        if not title:
            continue

        url_el = None
        if settings["url_selector"]:
            url_el = node.select_one(settings["url_selector"])
        if url_el is None:
            url_el = title_el
        href = url_el.get(settings["url_attribute"]) if url_el else None
        absolute_url = urljoin(settings["target_url"], href) if href else None

        price_el = node.select_one(settings["price_selector"])
        price_text = price_el.get_text(" ", strip=True) if price_el else ""
        price = parse_price_from_text(price_text, settings["price_pattern"])

        listing = {
            "id": node.get("id"),
            "title": title,
            "price": price,
            "url": absolute_url,
            "in_stock": is_in_stock(node, settings),
        }
        listings.append(listing)
    return listings


def fetch_listings(
    scraper: cloudscraper.CloudScraper,
    settings: Dict[str, Any],
) -> List[Dict[str, Optional[str]]]:
    listings: List[Dict[str, Optional[str]]] = []
    for page in range(1, settings["max_pages"] + 1):
        url = with_page(settings["target_url"], page)
        response: Response = scraper.get(url, timeout=settings["http_timeout"])
        response.raise_for_status()
        page_listings = parse_page(response.text, settings)
        if not page_listings:
            break
        listings.extend(page_listings)
        if len(page_listings) < 5:
            break
    return listings


def summarize(listings: List[Dict[str, Optional[str]]], settings: Dict[str, Any]) -> str:
    if not listings:
        return "no qualifying offers"
    parts: List[str] = []
    limit = max(1, settings["summary_limit"])
    for listing in listings[:limit]:
        title = listing.get("title") or "Unnamed"
        trimmed = title if len(title) <= 48 else f"{title[:47]}..."
        parts.append(f"{trimmed} @ {format_price(listing.get('price'))}")
    if len(listings) > limit:
        parts.append(f"+{len(listings) - limit} more")
    return "; ".join(parts)


def print_header(settings: Dict[str, Any]) -> None:
    print(f"Generic Product Monitor for: {settings['product_name']}")
    print(f"  Target URL : {settings['target_url']}")
    threshold = settings.get("price_threshold")
    if threshold is not None:
        print(f"  Price cap  : {format_price(threshold)}")
    else:
        print("  Price cap  : none (alert on every in-stock item)")
    print(f"  Check every: {settings['check_interval']} seconds")
    print(f"  Max pages  : {settings['max_pages']}")
    print()



def monitor() -> None:
    try:
        settings = load_settings()
    except RuntimeError as exc:
        print(f"Configuration error: {exc}")
        sys.exit(1)

    scraper = build_scraper(settings["user_agent"])
    push_config: Optional[Dict[str, str]] = None

    if settings["push_dry_run"]:
        print("Push dry run enabled; notifications will be logged only.")
    else:
        try:
            push_config = ensure_push_config(settings)
        except RuntimeError as exc:
            print("Push configuration missing; enabling dry-run mode.")
            print(f"  Details: {exc}")
            settings["push_dry_run"] = True

    print_header(settings)
    if settings["push_dry_run"]:
        print("Notifications: dry run (no push will be sent)\n")
    elif push_config:
        print(f"Notifications: ntfy -> {push_config['server']}/{push_config['topic']}\n")

    alerted: Dict[str, Optional[Decimal]] = {}
    last_summary = "waiting for first check"

    def handle_signal(signum, _frame):
        raise GracefulExit(f"Received signal {signum}")

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    while True:
        start = time.perf_counter()
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            listings = fetch_listings(scraper, settings)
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

        qualifying: List[Dict[str, Optional[str]]] = []
        threshold = settings.get("price_threshold")
        for item in listings:
            price = item.get("price")
            if threshold is not None:
                if price is None or price > threshold:
                    continue
            elif price is None and not settings["include_without_price"]:
                continue
            if settings["require_in_stock"] and not item.get("in_stock"):
                continue
            qualifying.append(item)

        if qualifying:
            print(f"[{timestamp}] Found {len(qualifying)} qualifying offer(s):")
            for listing in qualifying:
                print(
                    f"  - {listing['title']} | {format_price(listing.get('price'))} | "
                    f"{listing.get('url') or '(no link)'}"
                )
                item_id = listing.get("id") or listing.get("url") or listing.get("title")
                last_price = alerted.get(item_id)
                current_price = listing.get("price")
                if item_id is None:
                    continue
                if item_id not in alerted:
                    should_alert = True
                elif current_price is None:
                    should_alert = False
                elif last_price is None:
                    should_alert = True
                else:
                    should_alert = current_price < last_price
                if should_alert:
                    if settings["push_dry_run"]:
                        target = (
                            f"{push_config['server']}/{push_config['topic']}"
                            if push_config
                            else "(not configured)"
                        )
                        print("    [dry-run] Would send push notification:")
                        print("       -> Target:", target)
                        print(
                            "       -> Message:",
                            f"{listing['title']} @ {format_price(current_price)}",
                        )
                        alerted[item_id] = current_price
                    else:
                        try:
                            assert push_config is not None
                            send_push_notification(push_config, settings, listing)
                            alerted[item_id] = current_price
                        except RequestException as exc:
                            print(f"    Failed to send push notification: {exc}")
        else:
            print(
                f"[{timestamp}] No qualifying offers (price threshold or stock conditions not met)."
            )

        active_ids = {listing.get("id") or listing.get("url") or listing.get("title") for listing in qualifying}
        for key in list(alerted.keys()):
            if key not in active_ids:
                alerted.pop(key, None)

        last_summary = summarize(qualifying, settings)
        elapsed = time.perf_counter() - start
        sleep_for = max(0, settings["check_interval"] - int(elapsed))
        if sleep_for > 0:
            eta = datetime.now() + timedelta(seconds=sleep_for)
            line = COUNTDOWN_TEMPLATE.format(
                eta=eta.strftime("%Y-%m-%d %H:%M:%S"),
                seconds=sleep_for,
                summary=last_summary,
            )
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
