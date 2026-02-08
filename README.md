## llm-council

### Price scraper (BeautifulSoup)

Install:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Run (scrape one page):

```bash
python3 scrape_prices.py "https://example.com/products" --product ".product-card" --name ".title" --price ".price" --pretty
```

Run (single product page):

```bash
python3 scrape_prices.py "https://example.com/p/123" --name "h1" --price "[data-test='price']" --pretty
```

Run (European format prices with comma as decimal):

```bash
python3 scrape_prices.py "https://example.eu/products" --price ".price" --decimal-sep "," --thousands-sep "." --pretty
```

Options:
- `--product`: Optional CSS selector for product containers
- `--name`: CSS selector for product name
- `--price`: CSS selector for price (required)
- `--decimal-sep`: Decimal separator (`.` or `,`, default: `.`)
- `--thousands-sep`: Thousands separator (default: `,`)
- `--retries`: Max retry attempts (default: 3)
- `--backoff`: Exponential backoff factor (default: 2.0)
- `--verbose`: Enable debug logging

Security:
- Only HTTPS URLs allowed
- Blocks private IPs, localhost, and cloud metadata endpoints
