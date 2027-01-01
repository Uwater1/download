"""Download max-history 1h US stock prices into history/1h as Zstd-17 Parquet."""
import argparse
import json
import os
import re
import time
import urllib.request
from pathlib import Path

import pandas as pd
import yfinance as yf

from storage import (
    ROOT,
    merge_prices,
    normalize_prices,
    read_prices,
    write_parquet,
)

INTERVAL = '1h'
# Yahoo/yfinance caps intraday 1h history at 730 days; period='max' requests that limit.
PERIOD = 'max'
COMPRESSION_LEVEL = 17
SEC_TICKER_URLS = (
    'https://www.sec.gov/files/company_tickers_exchange.json',
    'https://www.sec.gov/files/company_tickers.json',
)
DEFAULT_USER_AGENT = 'Financial Data Downloader research@example.com'
SYMBOL_RE = re.compile(r'^[A-Z0-9][A-Z0-9\-]{0,14}$')


def normalize_symbol(symbol):
    """Return a safe Yahoo-style uppercase ticker symbol."""
    symbol = str(symbol).strip().upper().replace('.', '-')
    if not SYMBOL_RE.fullmatch(symbol):
        raise ValueError(f'Invalid ticker symbol: {symbol!r}')
    return symbol


def tickers_from_sec_payload(payload):
    """Extract normalized, de-duplicated tickers from either SEC ticker JSON format."""
    tickers = set()

    def add(value):
        if value is None:
            return
        try:
            tickers.add(normalize_symbol(value))
        except ValueError:
            pass

    if isinstance(payload, dict) and 'fields' in payload and 'data' in payload:
        try:
            ticker_index = list(payload['fields']).index('ticker')
        except (TypeError, ValueError):
            ticker_index = None
        if ticker_index is not None:
            for row in payload.get('data') or []:
                if isinstance(row, (list, tuple)) and len(row) > ticker_index:
                    add(row[ticker_index])
    elif isinstance(payload, dict):
        for value in payload.values():
            if isinstance(value, dict):
                add(value.get('ticker'))
            elif isinstance(value, str):
                add(value)
    elif isinstance(payload, list):
        for value in payload:
            if isinstance(value, dict):
                add(value.get('ticker'))
            elif isinstance(value, str):
                add(value)

    return sorted(tickers)


def _fetch_json(url, user_agent, timeout):
    request = urllib.request.Request(
        url,
        headers={
            'User-Agent': user_agent,
            'Accept': 'application/json',
            'Accept-Encoding': 'identity',
        },
    )
    response = urllib.request.urlopen(request, timeout=timeout)
    try:
        raw = response.read()
    finally:
        close = getattr(response, 'close', None)
        if close is not None:
            close()
    if isinstance(raw, bytes):
        raw = raw.decode('utf-8')
    return json.loads(raw)


def fetch_us_tickers(user_agent=None, timeout=30, urls=SEC_TICKER_URLS):
    """Fetch the complete SEC company ticker list and return valid Yahoo symbols."""
    user_agent = user_agent or os.environ.get('SEC_USER_AGENT') or DEFAULT_USER_AGENT
    errors = []
    for url in urls:
        try:
            payload = _fetch_json(url, user_agent, timeout)
        except Exception as error:
            errors.append(f'{url}: {error}')
            continue
        tickers = tickers_from_sec_payload(payload)
        if tickers:
            return tickers
        errors.append(f'{url}: no tickers found')
    raise RuntimeError('Unable to fetch SEC US ticker list: ' + '; '.join(errors))


# Backwards-friendly alias for callers that refer to the SEC source by name.
fetch_sec_tickers = fetch_us_tickers


def load_tickers_file(path):
    """Load tickers from a SEC-style JSON file or a text/CSV list."""
    path = Path(path)
    text = path.read_text(encoding='utf-8')
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        tickers = set()
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            for token in re.split(r'[\s,]+', line):
                try:
                    tickers.add(normalize_symbol(token))
                except ValueError:
                    pass
        return sorted(tickers)
    return tickers_from_sec_payload(payload)


def _extract_symbol_frame(data, symbol):
    """Extract and normalize one ticker's frame from a batched yfinance response."""
    if data is None or data.empty:
        return None
    if isinstance(data.columns, pd.MultiIndex):
        for level in range(data.columns.nlevels):
            values = data.columns.get_level_values(level)
            if symbol in values:
                frame = data.xs(symbol, axis=1, level=level)
                if isinstance(frame, pd.DataFrame):
                    frame = frame.dropna(how='all')
                    return frame if not frame.empty else None
        return None
    return data.dropna(how='all')


def _download_batch(symbols, period, interval, timeout):
    target = symbols[0] if len(symbols) == 1 else symbols
    return yf.download(
        target,
        period=period,
        interval=interval,
        auto_adjust=True,
        ignore_tz=False,
        progress=False,
        threads=False,
        timeout=timeout,
    )


def _download_with_retries(symbols, period, interval, timeout, retries, retry_wait):
    last_error = None
    for attempt in range(max(0, retries) + 1):
        try:
            return _download_batch(symbols, period, interval, timeout)
        except Exception as error:
            last_error = error
            if attempt < retries:
                wait = retry_wait * (2 ** attempt)
                print(f'Batch starting {symbols[0]}: {error}; retrying in {wait:g}s', flush=True)
                time.sleep(wait)
    raise last_error


def save_price_history(frame, destination, compression_level=COMPRESSION_LEVEL):
    """Merge normalized 1h prices into destination using Zstd level 17 by default."""
    normalized = normalize_prices(frame)
    destination = Path(destination)
    if destination.exists():
        existing = read_prices(destination)
        merged = merge_prices([existing, normalized])
        try:
            pd.testing.assert_frame_equal(merged, existing)
            return merged, False
        except AssertionError:
            pass
    else:
        merged = normalized
    write_parquet(merged, destination, compression_level=compression_level)
    return merged, True


def download_symbols(
    symbols,
    output_root=ROOT,
    batch_size=50,
    period=PERIOD,
    interval=INTERVAL,
    timeout=30,
    retries=2,
    retry_wait=5.0,
    sleep_between_batches=1.0,
    compression_level=COMPRESSION_LEVEL,
):
    """Download and save 1h history for symbols; return success/failure statistics."""
    symbols = list(dict.fromkeys(normalize_symbol(symbol) for symbol in symbols))
    history_dir = Path(output_root) / 'history' / '1h'
    history_dir.mkdir(parents=True, exist_ok=True)
    if batch_size < 1:
        raise ValueError('batch_size must be at least 1')

    downloaded = []
    unchanged = []
    failed = {}
    total = len(symbols)

    for start in range(0, total, batch_size):
        batch = symbols[start:start + batch_size]
        try:
            data = _download_with_retries(
                batch, period, interval, timeout, retries, retry_wait
            )
        except Exception as error:
            if len(batch) > 1:
                print(f'Batch download failed ({error}); retrying {len(batch)} symbols individually', flush=True)
                for index, symbol in enumerate(batch, start=start + 1):
                    try:
                        single = _download_with_retries(
                            [symbol], period, interval, timeout, retries, retry_wait
                        )
                    except Exception as single_error:
                        failed[symbol] = str(single_error)
                        print(f'[{index}/{total}] {symbol}: FAILED: {single_error}', flush=True)
                        continue
                    _process_downloaded(symbol, single, history_dir, compression_level,
                                        downloaded, unchanged, failed, index, total)
                if start + batch_size < total and sleep_between_batches:
                    time.sleep(sleep_between_batches)
                continue
            symbol = batch[0]
            failed[symbol] = str(error)
            print(f'[{start + 1}/{total}] {symbol}: FAILED: {error}', flush=True)
            continue

        for offset, symbol in enumerate(batch):
            _process_downloaded(
                symbol, data, history_dir, compression_level,
                downloaded, unchanged, failed, start + offset + 1, total,
            )
        if start + batch_size < total and sleep_between_batches:
            time.sleep(sleep_between_batches)

    return {
        'downloaded': downloaded,
        'unchanged': unchanged,
        'failed': failed,
        'total': total,
    }


def _process_downloaded(symbol, data, history_dir, compression_level,
                        downloaded, unchanged, failed, index, total):
    frame = _extract_symbol_frame(data, symbol)
    if frame is None or frame.empty:
        failed[symbol] = 'Provider returned no rows'
        print(f'[{index}/{total}] {symbol}: FAILED: Provider returned no rows', flush=True)
        return
    try:
        merged, changed = save_price_history(
            frame, history_dir / f'{symbol}.parquet', compression_level=compression_level
        )
    except Exception as error:
        failed[symbol] = str(error)
        print(f'[{index}/{total}] {symbol}: FAILED: {error}', flush=True)
        return
    if changed:
        downloaded.append(symbol)
        status = 'updated'
    else:
        unchanged.append(symbol)
        status = 'unchanged'
    print(f'[{index}/{total}] {symbol}: {len(merged)} rows ({status})', flush=True)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--tickers', '--symbols', dest='tickers', nargs='+',
        help='Explicit symbols to download (default: all US stocks from SEC)',
    )
    parser.add_argument(
        '--tickers-file', type=Path,
        help='SEC JSON or newline/CSV ticker file to use instead of fetching SEC',
    )
    parser.add_argument('--output-root', type=Path, default=ROOT)
    parser.add_argument('--batch-size', type=int, default=50)
    parser.add_argument('--timeout', type=float, default=30)
    parser.add_argument('--retries', type=int, default=2)
    parser.add_argument('--retry-wait', type=float, default=5.0)
    parser.add_argument('--sleep', type=float, default=1.0,
                        help='Seconds to wait between batches')
    parser.add_argument('--limit', type=int,
                        help='Only process the first N symbols (useful for testing)')
    parser.add_argument('--fail-on-error', action='store_true',
                        help='Exit nonzero if any individual symbol fails')
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)

    if args.tickers:
        symbols = []
        for value in args.tickers:
            for token in re.split(r'[\s,]+', value):
                if token:
                    symbols.append(normalize_symbol(token))
    elif args.tickers_file:
        symbols = load_tickers_file(args.tickers_file)
    else:
        symbols = fetch_us_tickers()

    if args.limit is not None:
        symbols = symbols[:max(0, args.limit)]
    if not symbols:
        raise SystemExit('No ticker symbols to download')

    history_dir = args.output_root / 'history' / '1h'
    print(f'Downloading {PERIOD} period {INTERVAL} data for {len(symbols)} symbols into {history_dir}', flush=True)
    stats = download_symbols(
        symbols,
        output_root=args.output_root,
        batch_size=args.batch_size,
        timeout=args.timeout,
        retries=args.retries,
        retry_wait=args.retry_wait,
        sleep_between_batches=args.sleep,
        compression_level=COMPRESSION_LEVEL,
    )

    print(
        f"Completed: {len(stats['downloaded'])} updated, "
        f"{len(stats['unchanged'])} unchanged, {len(stats['failed'])} failed"
    )
    if stats['failed']:
        examples = ', '.join(list(stats['failed'])[:20])
        suffix = '...' if len(stats['failed']) > 20 else ''
        print(f"Failed symbols: {examples}{suffix}")

    successful = len(stats['downloaded']) + len(stats['unchanged'])
    if successful == 0:
        raise SystemExit('Downloads failed for all symbols')
    if args.fail_on_error and stats['failed']:
        raise SystemExit(f"Downloads failed for {len(stats['failed'])} symbols")
    return stats


if __name__ == '__main__':
    main()
