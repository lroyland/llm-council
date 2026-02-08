#!/usr/bin/env python3
"""
Scrape product prices from a URL using BeautifulSoup.

Examples:
  python scrape_prices.py "https://example.com/products" --price ".price"
  python scrape_prices.py "https://example.com/p/123" --name "h1" --price "[data-test='price']"
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import re
import sys
import time
from dataclasses import dataclass, asdict
from typing import Iterable, Optional
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stderr)]
)
logger = logging.getLogger(__name__)


class URLValidationError(Exception):
    """Raised when URL fails security validation."""
    pass


@dataclass(frozen=True)
class Product:
    name: Optional[str]
    price_text: Optional[str]
    price_value: Optional[float]
    currency: Optional[str]
    url: str


_PRICE_RE = re.compile(
    r"(?P<currency>[$€£¥])?\s*(?P<number>(?:\d{1,3}(?:[.,]\d{3})+|\d+)(?:[.,]\d{2})?)"
)


def _is_private_ip(ip_str: str) -> bool:
    """Check if IP address is private/internal."""
    try:
        ip = ipaddress.ip_address(ip_str)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except ValueError:
        return False


def validate_url(url: str) -> None:
    """
    Validate URL to prevent SSRF attacks.
    
    Raises:
        URLValidationError: If URL is unsafe
    """
    parsed = urlparse(url)
    
    # Only allow https
    if parsed.scheme not in ("https",):
        raise URLValidationError(f"Only https:// scheme allowed, got: {parsed.scheme}")
    
    # Block empty hostnames
    if not parsed.hostname:
        raise URLValidationError("URL must have a valid hostname")
    
    # Block private/internal IP addresses
    if _is_private_ip(parsed.hostname):
        raise URLValidationError(f"Private IP addresses not allowed: {parsed.hostname}")
    
    # Block localhost variants
    if parsed.hostname.lower() in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        raise URLValidationError(f"Localhost not allowed: {parsed.hostname}")
    
    # Block metadata endpoints (cloud providers)
    if parsed.hostname.lower() in ("169.254.169.254", "metadata.google.internal"):
        raise URLValidationError(f"Metadata endpoint blocked: {parsed.hostname}")
    
    logger.info(f"URL validation passed: {url}")


def _first_text(el) -> Optional[str]:
    if el is None:
        return None
    txt = el.get_text(" ", strip=True)
    return txt or None


def _parse_price(
    text: Optional[str],
    decimal_sep: str = ".",
    thousands_sep: str = ","
) -> tuple[Optional[float], Optional[str]]:
    """
    Parse price text with explicit separator configuration.
    
    Args:
        text: Raw price text
        decimal_sep: Decimal separator ('.' or ',')
        thousands_sep: Thousands separator (',' or '.' or '')
    
    Returns:
        (price_value, currency) tuple
    """
    if not text:
        return None, None
    
    m = _PRICE_RE.search(text)
    if not m:
        return None, None
    
    currency = m.group("currency") or None
    num = m.group("number")
    
    # Remove thousands separator, then replace decimal separator with '.'
    if thousands_sep:
        num = num.replace(thousands_sep, "")
    if decimal_sep != ".":
        num = num.replace(decimal_sep, ".")
    
    try:
        return float(num), currency
    except ValueError:
        logger.warning(f"Failed to parse price number: {num} (original: {text})")
        return None, currency


def fetch_html(
    url: str,
    user_agent: str,
    timeout_s: float,
    max_retries: int = 3,
    backoff_factor: float = 2.0
) -> str:
    """
    Fetch HTML with retry logic and exponential backoff.
    
    Args:
        url: Target URL (must be validated before calling)
        user_agent: User-Agent header
        timeout_s: Request timeout in seconds
        max_retries: Maximum retry attempts
        backoff_factor: Exponential backoff multiplier
    
    Returns:
        HTML content as string
    
    Raises:
        requests.RequestException: On persistent failures
    """
    session = requests.Session()
    
    for attempt in range(max_retries):
        try:
            logger.info(f"Fetching URL (attempt {attempt + 1}/{max_retries}): {url}")
            resp = session.get(
                url,
                headers={
                    "User-Agent": user_agent,
                    "Accept": "text/html,application/xhtml+xml"
                },
                timeout=timeout_s,
                allow_redirects=True
            )
            resp.raise_for_status()
            logger.info(f"Successfully fetched {len(resp.text)} bytes from {url}")
            return resp.text
            
        except requests.exceptions.Timeout as e:
            logger.warning(f"Timeout on attempt {attempt + 1}: {e}")
            if attempt == max_retries - 1:
                raise
            time.sleep(backoff_factor ** attempt)
            
        except requests.exceptions.HTTPError as e:
            # Don't retry on 4xx client errors (except 429 rate limit)
            if 400 <= e.response.status_code < 500 and e.response.status_code != 429:
                logger.error(f"Client error {e.response.status_code}: {e}")
                raise
            
            logger.warning(f"HTTP error on attempt {attempt + 1}: {e}")
            if attempt == max_retries - 1:
                raise
            
            # Exponential backoff with extra delay for rate limits
            delay = backoff_factor ** attempt
            if e.response.status_code == 429:
                delay *= 2
                logger.warning(f"Rate limited (429), waiting {delay}s before retry")
            time.sleep(delay)
            
        except requests.RequestException as e:
            logger.warning(f"Request failed on attempt {attempt + 1}: {e}")
            if attempt == max_retries - 1:
                raise
            time.sleep(backoff_factor ** attempt)
    
    raise requests.RequestException(f"Failed after {max_retries} attempts")


def scrape_products(
    *,
    url: str,
    html: str,
    product_selector: Optional[str],
    name_selector: Optional[str],
    price_selector: str,
    limit: int,
    decimal_sep: str = ".",
    thousands_sep: str = ","
) -> list[Product]:
    soup = BeautifulSoup(html, "lxml")

    containers: Iterable = [soup]
    if product_selector:
        containers = soup.select(product_selector)
        logger.info(f"Found {len(containers)} product containers")

    out: list[Product] = []
    for idx, c in enumerate(containers):
        try:
            price_el = c.select_one(price_selector)
            if price_el is None:
                logger.debug(f"Product {idx}: No price element found")
                continue

            name_el = c.select_one(name_selector) if name_selector else None
            name = _first_text(name_el)
            price_text = _first_text(price_el)
            price_value, currency = _parse_price(price_text, decimal_sep, thousands_sep)

            product = Product(
                name=name,
                price_text=price_text,
                price_value=price_value,
                currency=currency,
                url=url,
            )
            out.append(product)
            logger.debug(f"Product {idx}: name={name}, price={price_value}")
            
            if limit and len(out) >= limit:
                logger.info(f"Reached limit of {limit} products")
                break
                
        except Exception as e:
            logger.error(f"Error parsing product {idx}: {e}", exc_info=True)
            continue
    
    logger.info(f"Successfully scraped {len(out)} products")
    return out


def _build_argparser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Scrape product prices from a URL.")
    p.add_argument("url", help="Page URL to scrape (https:// only)")
    p.add_argument("--product", dest="product_selector", default=None, help="CSS selector for each product container")
    p.add_argument("--name", dest="name_selector", default=None, help="CSS selector for product name (relative to container)")
    p.add_argument("--price", dest="price_selector", required=True, help="CSS selector for price (relative to container)")
    p.add_argument("--limit", type=int, default=0, help="Max number of products to return (0 = no limit)")
    p.add_argument(
        "--decimal-sep",
        default=".",
        choices=[".", ","],
        help="Decimal separator (default: '.' for US/UK format)"
    )
    p.add_argument(
        "--thousands-sep",
        default=",",
        help="Thousands separator (default: ',' for US/UK format, use '' for none)"
    )
    p.add_argument(
        "--user-agent",
        default="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
        help="User-Agent header",
    )
    p.add_argument("--timeout", type=float, default=20.0, help="HTTP timeout seconds")
    p.add_argument("--retries", type=int, default=3, help="Max retry attempts")
    p.add_argument("--backoff", type=float, default=2.0, help="Exponential backoff factor")
    p.add_argument("--pretty", action="store_true", help="Pretty-print JSON")
    p.add_argument("--verbose", action="store_true", help="Enable debug logging")
    return p


def main(argv: list[str]) -> int:
    args = _build_argparser().parse_args(argv)
    
    if args.verbose:
        logger.setLevel(logging.DEBUG)
    
    try:
        # Validate URL for SSRF protection
        validate_url(args.url)
        
        # Fetch with retry logic
        html = fetch_html(
            args.url,
            args.user_agent,
            args.timeout,
            max_retries=args.retries,
            backoff_factor=args.backoff
        )
        
        # Parse products
        products = scrape_products(
            url=args.url,
            html=html,
            product_selector=args.product_selector,
            name_selector=args.name_selector,
            price_selector=args.price_selector,
            limit=args.limit,
            decimal_sep=args.decimal_sep,
            thousands_sep=args.thousands_sep if args.thousands_sep else ""
        )
        
        # Output JSON
        payload = [asdict(p) for p in products]
        if args.pretty:
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            print(json.dumps(payload, ensure_ascii=False))
        
        return 0
        
    except URLValidationError as e:
        logger.error(f"URL validation failed: {e}")
        return 3
    except requests.RequestException as e:
        logger.error(f"Request failed: {e}")
        return 2
    except Exception as e:
        logger.error(f"Unexpected error: {e}", exc_info=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
