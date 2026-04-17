#!/usr/bin/env python3
"""
Email Extractor Script
Universal CSV email extraction - auto-detects URL column.

Usage:
    python extract_emails.py [input.csv] [output.csv]

Features:
    - Auto-detects URL columns (website, url, link, site, etc.)
    - Fetches homepage, /contact, and /about pages
    - Extracts ALL emails found (not filtered)
    - Thread pool with configurable workers
    - Auto-saves progress every 50 URLs
    - 5s timeout, 2 retries
"""

import csv
import re
import time
import sys
import os
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlparse
import requests
from dataclasses import dataclass, field
from typing import Optional

# Configuration
MAX_WORKERS = 20
REQUEST_TIMEOUT = 5
MAX_RETRIES = 2
PROGRESS_SAVE_INTERVAL = 50

# Email regex pattern
EMAIL_PATTERN = re.compile(
    r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}',
    re.IGNORECASE
)

# URL column name patterns (case-insensitive)
URL_COLUMN_PATTERNS = [
    'website', 'url', 'link', 'site', 'web', 'homepage', 'home page',
    'website_url', 'web_url', 'site_url', 'company_url', 'company_website'
]


@dataclass
class EmailResult:
    url: str
    name: str = ''
    emails: list = field(default_factory=list)
    status: str = 'not_found'


def get_realistic_headers() -> dict:
    """Return realistic browser headers."""
    return {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.5',
        'Accept-Encoding': 'gzip, deflate',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1',
    }


def find_url_column(header_row: list) -> Optional[str]:
    """Auto-detect which column contains URLs."""
    for col in header_row:
        col_lower = col.lower().strip()
        for pattern in URL_COLUMN_PATTERNS:
            if pattern in col_lower:
                return col
    return None


def is_valid_url(url: str) -> bool:
    """Check if URL is valid."""
    if not url or not isinstance(url, str):
        return False
    url = url.strip()
    if not url.startswith(('http://', 'https://')):
        return False
    try:
        result = urlparse(url)
        return all([result.scheme, result.netloc])
    except Exception:
        return False


def build_page_url(base_url: str, path: str) -> str:
    """Build full URL from base and path."""
    base_url = base_url.rstrip('/')
    if path.startswith('/'):
        return base_url + path
    return urljoin(base_url + '/', path)


def fetch_page(session: requests.Session, url: str) -> tuple[Optional[str], str]:
    """Fetch a page URL."""
    for attempt in range(MAX_RETRIES):
        try:
            response = session.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
            if response.status_code == 404:
                return None, 'error_404'
            if response.status_code >= 400:
                return None, 'error_other'
            return response.text, 'success'
        except requests.exceptions.Timeout:
            if attempt == MAX_RETRIES - 1:
                return None, 'error_timeout'
            time.sleep(0.5)
        except requests.exceptions.RequestException:
            if attempt == MAX_RETRIES - 1:
                return None, 'error_other'
            time.sleep(0.5)
    return None, 'error_other'


def extract_emails(html_content: str) -> set:
    """Extract all email addresses from HTML."""
    if not html_content:
        return set()
    emails = set(EMAIL_PATTERN.findall(html_content.lower()))
    valid_emails = {e for e in emails if len(e) > 5 and '@' in e and '.' in e.split('@')[1]}
    return valid_emails


def process_url(row: dict, url_column: str) -> EmailResult:
    """Process a single URL - fetch homepage, /contact, /about."""
    url = row.get(url_column, '')
    name = row.get('name', row.get('company', row.get('business', '')))

    if not is_valid_url(url):
        return EmailResult(url=url, name=name, status='error_other')

    session = requests.Session()
    session.headers.update(get_realistic_headers())

    pages_to_check = [url]
    parsed = urlparse(url)
    base = f"{parsed.scheme}://{parsed.netloc}"
    pages_to_check.extend([
        build_page_url(base, '/contact'),
        build_page_url(base, '/about'),
    ])

    all_emails = set()
    final_status = 'not_found'

    for page_url in pages_to_check:
        html_content, status = fetch_page(session, page_url)

        if html_content:
            page_emails = extract_emails(html_content)
            if page_emails:
                all_emails.update(page_emails)

        if page_url == url:
            if status == 'error_404':
                final_status = 'error_404'
            elif status == 'error_timeout':
                final_status = 'error_timeout'
            elif status == 'error_other':
                final_status = 'error_other'

    if all_emails:
        return EmailResult(
            url=url,
            name=name,
            emails=sorted(all_emails),
            status='success'
        )

    return EmailResult(url=url, name=name, emails=[], status=final_status)


def save_progress(results: list, output_csv: str):
    """Save checkpoint file."""
    checkpoint_csv = output_csv.replace('.csv', '_checkpoint.csv')
    with open(checkpoint_csv, 'w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['name', 'website', 'emails', 'status'])
        for r in results:
            emails_str = '; '.join(r.emails) if r.emails else ''
            writer.writerow([r.name, r.url, emails_str, r.status])
    print(f"[CHECKPOINT] Saved {len(results)} results -> {checkpoint_csv}")


def main():
    parser = argparse.ArgumentParser(description='Extract emails from website URLs')
    parser.add_argument('input_csv', nargs='?', help='Input CSV file')
    parser.add_argument('output_csv', nargs='?', help='Output CSV file')
    parser.add_argument('-w', '--workers', type=int, default=MAX_WORKERS, help=f'Number of threads (default: {MAX_WORKERS})')
    args = parser.parse_args()

    # Determine input file
    if args.input_csv:
        input_csv = args.input_csv
    else:
        # Find first CSV in current directory
        csv_files = [f for f in os.listdir('.') if f.endswith('.csv')]
        if csv_files:
            input_csv = csv_files[0]
        else:
            print("ERROR: No CSV file found. Usage: python extract_emails.py [input.csv]")
            sys.exit(1)

    if not os.path.exists(input_csv):
        print(f"ERROR: File not found: {input_csv}")
        sys.exit(1)

    output_csv = args.output_csv or input_csv.replace('.csv', '_emails.csv')

    print(f"Reading URLs from: {input_csv}")

    # Read CSV and detect URL column
    rows = []
    url_column = None

    with open(input_csv, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames

        if fieldnames:
            url_column = find_url_column(fieldnames)
            if url_column:
                print(f"Auto-detected URL column: '{url_column}'")
            else:
                print("WARNING: Could not auto-detect URL column. Looking for 'website'...")
                url_column = 'website'

        for row in reader:
            url_val = row.get(url_column, '')
            if is_valid_url(url_val):
                rows.append(row)

    if not rows:
        print("ERROR: No valid URLs found in CSV")
        sys.exit(1)

    print(f"Found {len(rows)} valid URLs")
    print(f"Using {args.workers} threads")
    print("-" * 60)

    results = []
    processed = 0

    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {executor.submit(process_url, row, url_column): row for row in rows}

        for future in as_completed(futures):
            processed += 1
            result = future.result()
            results.append(result)

            if processed % PROGRESS_SAVE_INTERVAL == 0:
                save_progress(results, output_csv)

            if processed % 100 == 0:
                print(f"Processed: {processed}/{len(rows)}")

            if result.emails:
                emails_str = '; '.join(result.emails)
                print(f"[{processed}] {emails_str}")

    # Save final results
    print(f"\n{'='*60}")
    print(f"Writing results to: {output_csv}")

    with open(output_csv, 'w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['name', 'website', 'emails', 'status'])
        for r in results:
            emails_str = '; '.join(r.emails) if r.emails else ''
            writer.writerow([r.name, r.url, emails_str, r.status])

    # Summary
    total = len(results)
    successful = sum(1 for r in results if r.status == 'success')

    print(f"\nSummary:")
    print(f"  Total: {total}")
    print(f"  Emails found: {successful}")
    print(f"  Success rate: {successful/total*100:.1f}%")


if __name__ == "__main__":
    main()
