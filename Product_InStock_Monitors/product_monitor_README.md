# Generic Product Monitor

Monitor any web product listing and receive push notifications (via [ntfy](https://ntfy.sh)) when
items meet your price and availability criteria. This tool uses CSS selectors that you supply to
extract titles, prices, links, and stock status, so it can adapt to most ecommerce pages.

## Requirements

- Python 3.9+
- `pip install cloudscraper requests beautifulsoup4`
- Access to an ntfy topic (public or self-hosted) and the ntfy mobile/desktop app

## Quick Start

1. **Collect CSS selectors** for the site you want to monitor (use your browser dev tools).
   - `ITEM_SELECTOR`: element wrapping an individual result card/row
   - `TITLE_SELECTOR`: element containing the product title inside the card
   - `PRICE_SELECTOR`: element containing the price text
   - Optional: `URL_SELECTOR`, `IN_STOCK_SELECTOR`, etc. (see below)
2. **Set environment variables** before running the script. Example PowerShell session:

   ```powershell
   set TARGET_URL=https://store.example.com/search?q=headphones
   set ITEM_SELECTOR=.product-card
   set TITLE_SELECTOR=.product-card__title
   set PRICE_SELECTOR=.product-card__price
   set IN_STOCK_SELECTOR=.availability
   set OUT_OF_STOCK_KEYWORDS=out of stock|sold out
   set PRICE_THRESHOLD=149.99
   set PRODUCT_NAME=Wireless Headphones
   set NTFY_TOPIC=my-secret-topic-123
   set PUSH_DRY_RUN=0
   python Useful_Scripts/generic_product_monitor.py
   ```

3. **Subscribe to the ntfy topic** (`my-secret-topic-123` in the example) in the ntfy app or via
   browser to receive push notifications.
4. Keep the console window open. Press `Ctrl+C` when you want to stop monitoring.

## Configuration Reference

| Variable | Required | Description |
|----------|----------|-------------|
| `TARGET_URL` | ✅ | Listing page to poll. Supports `{page}` placeholder for pagination. |
| `ITEM_SELECTOR` | ✅ | CSS selector for each product container. |
| `TITLE_SELECTOR` | ✅ | CSS selector (inside `ITEM_SELECTOR`) containing the product title. |
| `PRICE_SELECTOR` | ✅ | CSS selector for the price element. |
| `URL_SELECTOR` | Optional | Selector for the anchor containing the product link. Defaults to the title element. |
| `URL_ATTRIBUTE` | Optional | Attribute to read the link from (default `href`). |
| `PRICE_PATTERN` | Optional | Regex to capture the numeric price (default matches digits/commas/periods). |
| `PRICE_THRESHOLD` | Optional | Maximum acceptable price. If omitted, every in-stock item triggers an alert. |
| `INCLUDE_LISTINGS_WITHOUT_PRICE` | Optional | Set to `1` to alert even when price is missing. |
| `REQUIRE_IN_STOCK` | Optional | Default `1`. Set `0` to include listings regardless of stock text. |
| `IN_STOCK_SELECTOR` | Optional | Selector whose text indicates stock status (falls back to full card text). |
| `IN_STOCK_KEYWORDS` | Optional | `|`-separated keywords that *must* be present to call it in stock. |
| `OUT_OF_STOCK_KEYWORDS` | Optional | `|`-separated keywords that mark an item as out of stock (default `out of stock|sold out|notify|pre-order|coming soon`). |
| `PRODUCT_NAME` | Optional | Friendly label used in logs and notification title (default `target product`). |
| `CHECK_INTERVAL_SECONDS` | Optional | Poll frequency (minimum 30 seconds, default 300). |
| `MAX_PAGES` | Optional | Number of pages to scan (default 1). For numbered pagination, ensure `TARGET_URL` handles page changes. |
| `HTTP_TIMEOUT_SECONDS` | Optional | Timeout for each request (default 20). |
| `HTTP_USER_AGENT` | Optional | Override the User-Agent header sent to the site. |
| `SUMMARY_LIMIT` | Optional | Number of items shown in the status summary line (default 2). |
| `PUSH_DRY_RUN` | Optional | Set to `1` to log notifications without sending them. Useful for setup/testing. |
| `NTFY_SERVER` | Optional | Base ntfy server URL (default `https://ntfy.sh`). |
| `NTFY_TOPIC` | Required when `PUSH_DRY_RUN=0` | ntfy topic name/device subscription. |
| `NTFY_TITLE` | Optional | Notification title (default `Availability alert`). |
| `NTFY_PRIORITY` | Optional | ntfy priority (`max`, `high`, `default`, `low`, `min`). |
| `NTFY_TAGS` | Optional | Comma-separated emoji/labels for ntfy. |
| `NTFY_TOKEN` | Optional | Bearer token for private ntfy topics. |

## Pagination Tips

- If the site uses `page=2`, `page=3`, etc., simply set `MAX_PAGES` and the script will replace
  the first `page=` occurrence. Example: `https://example.com/search?q=mouse&page=1`.
- If the URL uses a different pattern, include `{page}` in `TARGET_URL`, e.g.
  `https://example.com/listing?p={page}`. The placeholder is replaced with `1..MAX_PAGES`.

## Testing Without Sending Pushes

Set `PUSH_DRY_RUN=1`. The script will still fetch and evaluate listings, but instead of sending
push notifications it prints the would-be payload so you can verify selectors and filters.

## Safety Notes

- Respect the target website's terms of service and rate limits. Increase `CHECK_INTERVAL_SECONDS`
  if you encounter errors or wish to reduce load.
- Keep your ntfy topic name private if you do not want others to receive the same alerts. Use a
  random suffix or a self-hosted ntfy instance for sensitive topics.
- Store environment variables in a secure location (`.env` file, secret manager) rather than hard
  coding them into the script.

Happy monitoring!
