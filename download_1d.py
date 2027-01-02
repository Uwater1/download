"""Download max-history 1d stocks, indexes, ETFs, crypto, FX, bonds, and futures into history/1d."""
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

INTERVAL = '1d'
# Daily history is available back to each instrument's inception with period='max'.
PERIOD = 'max'
COMPRESSION_LEVEL = 17
SEC_TICKER_URLS = (
    'https://www.sec.gov/files/company_tickers_exchange.json',
    'https://www.sec.gov/files/company_tickers.json',
)
DEFAULT_USER_AGENT = 'Financial Data Downloader research@example.com'
SYMBOL_RE = re.compile(r'^(?:\^)?[A-Z0-9][A-Z0-9.\-=]{0,19}$')

US_INDEX_SYMBOLS = (
    '^GSPC', '^NDX', '^IXIC', '^DJI', '^RUT', '^NYA', '^XAX',
    '^VIX', '^VXN', '^VXD', '^RVX', '^OVX', '^GVZ', '^VVIX',
    '^TNX', '^TYX', '^FVX', '^IRX',
    '^SOX', '^HUI', '^XAU', '^OSX', '^DJT', '^DJU', '^SP500TR', '^SPGSCI',
)

GLOBAL_INDEX_SYMBOLS = (
    # Americas
    '^GSPTSE', '^MXX', '^BVSP', 'MERV.BA', 'BVL.LM',
    # Europe
    '^FTSE', '^FTMC', '^GDAXI', '^MDAXI', '^SDAXI', '^TECDAX',
    '^FCHI', '^STOXX50E', '^STOXX', '^AEX', '^BFX', '^IBEX',
    '^SSMI', '^ATX', '^OMX', '^OMXC25', '^OMXH25', 'OSEAX.OL', 'OSEBX.OL',
    '^ISEQ', 'PSI20.LS', 'WIG20.WA', 'FTSEMIB.MI', 'XU100.IS',
    # Asia-Pacific
    '^N225', '^HSI', '^HSCE', '000001.SS', '000016.SS', '000300.SS',
    '399001.SZ', '^KS11', '^KQ11', '^TWII', '^STI', '^KLSE', '^JKSE',
    '^SET', 'PSEI.PS', '^AXJO', '^AORD', '^NZ50', '^BSESN', '^NSEI',
    '^NSEBANK',
    # Middle East and Africa
    '^TA125.TA', '^TASI.SR', '^JN0U.JO', '^CASE30', 'DFMGI.AE',
)

INDEX_SYMBOLS = tuple(dict.fromkeys(US_INDEX_SYMBOLS + GLOBAL_INDEX_SYMBOLS))

MAJOR_ETF_SYMBOLS = (
    # Broad US market
    'SPY', 'QQQ', 'DIA', 'IWM', 'VTI', 'VOO', 'IVV', 'ITOT', 'SPLG', 'SCHB',
    'SCHX', 'VV', 'VTHR', 'IWB', 'IWV', 'IWF', 'IWD', 'IWO', 'IWN', 'IWP',
    'IWR', 'IWS', 'VO', 'VB', 'VOT', 'VOE', 'VBR', 'VTV', 'VUG', 'VIG',
    'VYM', 'VYMI', 'QQQM', 'QQQJ', 'ONEQ', 'EPS', 'PRF', 'FNDX', 'SPYG',
    'SPYV', 'SPYD', 'SPHQ', 'SPHD', 'NOBL', 'QUAL', 'MTUM', 'VLUE', 'SIZE',
    'USMV', 'SPLV', 'DVY', 'HDV', 'DGRO', 'DIVO', 'JEPI', 'JEPQ', 'XYLD',
    'QYLD', 'RYLD', 'SDY',
    # Small and mid caps
    'IJR', 'IJH', 'IJT', 'IJS', 'IJK', 'MDY', 'SLYG', 'SLYV', 'MVV',
    'SCHA', 'SCHM', 'SPSM', 'SPMD',
    # International and global
    'VXUS', 'VEU', 'VEA', 'VWO', 'VSS', 'SCZ', 'EFA', 'EEM', 'IEFA', 'IEMG',
    'ACWI', 'ACWX', 'AAXJ', 'EWJ', 'EWG', 'EWU', 'EWQ', 'EWI', 'EWN', 'EWP',
    'EWO', 'EWK', 'EWD', 'EWH', 'EWS', 'EWT', 'EWW', 'EWY', 'EWZ', 'EWA',
    'EWC', 'EWM', 'EZA', 'TUR', 'EIDO', 'THD', 'EPHE', 'VNM', 'INDA', 'SMIN',
    'EPI', 'KWEB', 'FXI', 'MCHI', 'ASHR', 'GXC', 'CQQQ', 'KBA', 'SCHF',
    'SCHE', 'SCHC',
    # Sectors and industries
    'XLF', 'XLK', 'XLE', 'XLV', 'XLY', 'XLP', 'XLI', 'XLB', 'XLRE', 'XLU',
    'XLC', 'SMH', 'SOXX', 'PSI', 'XBI', 'IBB', 'XPH', 'XRT', 'XOP', 'XME',
    'XHB', 'ITB', 'KRE', 'KBE', 'KIE', 'IAK', 'IAT', 'IYR', 'ITA', 'JETS',
    'IYT', 'XAR', 'PPA', 'XTL', 'XTN', 'IHI', 'IHF', 'IYK', 'IYC', 'IYG',
    'IYF', 'IYH', 'IYJ', 'IYM', 'IYE', 'IYW', 'IYZ',
    # Commodities
    'GLD', 'IAU', 'SLV', 'USO', 'UNG', 'UCO', 'SCO', 'DBA', 'DBC', 'GSG',
    'PDBC', 'COMT', 'GDX', 'GDXJ', 'SIL', 'SILJ', 'PPLT', 'PALL', 'CPER',
    'WOOD', 'CUT', 'URA', 'URNM', 'LIT', 'REMX', 'COPX', 'PICK', 'GNR',
    # Bonds and income
    'AGG', 'BND', 'BNDX', 'TLT', 'IEF', 'SHY', 'GOVT', 'EDV', 'ZROZ', 'TIP',
    'SCHP', 'LQD', 'VCIT', 'VCSH', 'VGIT', 'VGLT', 'VGSH', 'HYG', 'JNK',
    'BKLN', 'SRLN', 'EMB', 'PCY', 'MUB', 'TFI', 'VTEB', 'MBB', 'VMBS',
    'BSV', 'BIV', 'BLV', 'FLOT', 'ICSH', 'SGOV', 'BIL', 'SHV', 'TBIL',
    'USFR', 'JPST', 'MINT', 'NEAR',
    # Real estate
    'VNQ', 'VNQI', 'ICF', 'REET', 'SCHH', 'RWR',
    # Thematic and leveraged
    'ARKK', 'ARKQ', 'ARKW', 'ARKG', 'ARKF', 'ARKX', 'ICLN', 'TAN', 'FAN',
    'PBW', 'QCLN', 'BOTZ', 'ROBO', 'AIQ', 'SKYY', 'CLOU', 'WCLD', 'HACK',
    'BUG', 'GAMR', 'ESPO', 'BETZ', 'MJ', 'YOLO', 'MSOS', 'TQQQ',
    'SQQQ', 'SPXL', 'SPXU', 'UPRO', 'TNA', 'TZA', 'SOXL', 'SOXS',
)

# Additional markets with long daily history that are not covered by the 1h
# equity/index/ETF universe above.
CRYPTO_SYMBOLS = (
    # Major cryptocurrencies (USD and selected cross/quote pairs)
    'BTC-USD', 'ETH-USD', 'BNB-USD', 'SOL-USD', 'XRP-USD', 'ADA-USD',
    'AVAX-USD', 'DOGE-USD', 'TRX-USD', 'DOT-USD', 'LINK-USD', 'MATIC-USD',
    'TON-USD', 'SHIB-USD', 'LTC-USD', 'BCH-USD', 'ATOM-USD', 'UNI-USD',
    'ETC-USD', 'XLM-USD', 'ALGO-USD', 'FIL-USD', 'NEAR-USD', 'APT-USD',
    'ARB-USD', 'OP-USD', 'SUI-USD', 'AAVE-USD', 'MKR-USD', 'LDO-USD',
    'ICP-USD', 'VET-USD', 'INJ-USD', 'IMX-USD', 'HBAR-USD', 'CRO-USD',
    'GRT-USD', 'SAND-USD', 'MANA-USD', 'RENDER-USD', 'WIF-USD', 'BONK-USD',
    'PEPE-USD', 'FLOKI-USD', 'SEI-USD', 'FET-USD', 'TAO-USD', 'STX-USD',
    'RUNE-USD', 'THETA-USD', 'EOS-USD', 'XTZ-USD', 'FLOW-USD', 'KAS-USD',
    'WLD-USD', 'TIA-USD', 'JUP-USD', 'PYTH-USD', 'ONDO-USD', 'ENA-USD',
    'BTC-EUR', 'ETH-EUR', 'BTC-GBP', 'ETH-GBP', 'BTC-JPY', 'ETH-JPY',
    'ETH-BTC', 'SOL-BTC', 'XRP-BTC',
)

FOREX_SYMBOLS = (
    # Major pairs
    'EURUSD=X', 'GBPUSD=X', 'USDJPY=X', 'USDCHF=X', 'USDCAD=X',
    'AUDUSD=X', 'NZDUSD=X',
    # Major crosses
    'EURGBP=X', 'EURJPY=X', 'EURCHF=X', 'EURAUD=X', 'EURCAD=X', 'EURNZD=X',
    'GBPJPY=X', 'GBPCHF=X', 'GBPAUD=X', 'GBPCAD=X', 'GBPNZD=X',
    'AUDJPY=X', 'AUDCHF=X', 'AUDCAD=X', 'AUDNZD=X',
    'CADJPY=X', 'CADCHF=X', 'CHFJPY=X', 'NZDJPY=X', 'NZDCAD=X', 'NZDCHF=X',
    # US dollar index and much of the USD quote universe
    'DX-Y.NYB', 'XAUUSD=X', 'XAGUSD=X',
    'USDCNY=X', 'USDCNH=X', 'USDHKD=X', 'USDMXN=X', 'USDBRL=X', 'USDINR=X',
    'USDKRW=X', 'USDSGD=X', 'USDTWD=X', 'USDTHB=X', 'USDIDR=X', 'USDMYR=X',
    'USDPHP=X', 'USDPLN=X', 'USDTRY=X', 'USDZAR=X', 'USDSEK=X', 'USDNOK=X',
    'USDDKK=X', 'USDILS=X', 'USDRUB=X', 'USDUAH=X', 'USDARS=X', 'USDCLP=X',
    'USDCOP=X', 'USDPEN=X', 'USDSAR=X', 'USDAED=X', 'USDQAR=X', 'USDBHD=X',
    'USDKWD=X', 'USDEGP=X', 'USDNGN=X', 'USDKES=X', 'USDHUF=X', 'USDCZK=X',
)

BOND_SYMBOLS = (
    # Treasury yield indexes
    '^IRX', '^FVX', '^TNX', '^TYX',
    # Treasury, government, and short-rate futures
    'ZB=F', 'UB=F', 'ZN=F', 'TN=F', 'ZF=F', 'ZT=F', 'ZQ=F',
    # Additional fixed-income ETFs beyond the main list
    'TLH', 'IGSB', 'IGIB', 'IGLB', 'IGOV', 'BWX', 'EMLC', 'EMHY', 'HYLB',
    'USHY', 'JAAA', 'JBBB', 'BINC', 'FLOT',
    # Core bond ETFs retained here for a bonds-only universe
    'AGG', 'BND', 'BNDX', 'TLT', 'IEF', 'SHY', 'GOVT', 'EDV', 'ZROZ', 'TIP',
    'SCHP', 'LQD', 'VCIT', 'VCSH', 'VGIT', 'VGLT', 'VGSH', 'HYG', 'JNK',
    'BKLN', 'SRLN', 'EMB', 'PCY', 'MUB', 'TFI', 'VTEB', 'MBB', 'VMBS',
    'BSV', 'BIV', 'BLV', 'ICSH', 'SGOV', 'BIL', 'SHV', 'TBIL', 'USFR',
    'JPST', 'MINT', 'NEAR',
)

FUTURES_SYMBOLS = (
    # Energy
    'CL=F', 'BZ=F', 'NG=F', 'RB=F', 'HO=F',
    # Metals
    'GC=F', 'SI=F', 'PL=F', 'PA=F', 'HG=F',
    # Agriculture and livestock
    'ZC=F', 'ZW=F', 'ZS=F', 'ZL=F', 'ZM=F', 'KE=F', 'KC=F', 'SB=F',
    'CT=F', 'CC=F', 'OJ=F', 'LE=F', 'HE=F', 'GF=F',
    # Equity index and volatility futures
    'ES=F', 'NQ=F', 'YM=F', 'RTY=F', 'VX=F',
)

EXTRA_SYMBOLS = tuple(dict.fromkeys(
    CRYPTO_SYMBOLS + FOREX_SYMBOLS + BOND_SYMBOLS + FUTURES_SYMBOLS
))
ADDITIONAL_SYMBOLS = EXTRA_SYMBOLS


def normalize_symbol(symbol):
    """Return a safe Yahoo-style uppercase ticker or index symbol."""
    symbol = str(symbol).strip().upper()
    if symbol and not symbol.startswith('^') and '.' in symbol:
        # SEC class shares use BRK.B while Yahoo uses BRK-B; preserve exchange
        # suffixes such as FTSEMIB.MI and XU100.IS used by Yahoo global indexes.
        if not re.search(r'\.[A-Z]{2,3}$', symbol):
            symbol = symbol.replace('.', '-')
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


def fetch_universe_tickers(
    user_agent=None,
    timeout=30,
    include_stocks=True,
    include_indexes=True,
    include_etfs=True,
    include_crypto=True,
    include_forex=True,
    include_bonds=True,
    include_futures=True,
):
    """Return sorted unique symbols for all 1h categories plus crypto, FX, bonds, and futures."""
    symbols = set()
    if include_stocks:
        symbols.update(fetch_us_tickers(user_agent=user_agent, timeout=timeout))
    if include_indexes:
        symbols.update(INDEX_SYMBOLS)
    if include_etfs:
        symbols.update(MAJOR_ETF_SYMBOLS)
    if include_crypto:
        symbols.update(CRYPTO_SYMBOLS)
    if include_forex:
        symbols.update(FOREX_SYMBOLS)
    if include_bonds:
        symbols.update(BOND_SYMBOLS)
    if include_futures:
        symbols.update(FUTURES_SYMBOLS)
    return sorted(symbols)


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


def load_skip_existing_list(path):
    """Load normalized symbols from a newline/whitespace/CSV list."""
    symbols = set()
    text = Path(path).read_text(encoding='utf-8')
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        for token in re.split(r'[\s,]+', line):
            if token:
                symbols.add(normalize_symbol(token))
    return symbols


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
    """Merge normalized 1d prices into destination using Zstd level 17 by default."""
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
    skip_existing=False,
    skip_existing_list=None,
):
    """Download and save 1d history for symbols; return success/failure statistics."""
    symbols = list(dict.fromkeys(normalize_symbol(symbol) for symbol in symbols))
    history_dir = Path(output_root) / 'history' / '1d'
    history_dir.mkdir(parents=True, exist_ok=True)
    if batch_size < 1:
        raise ValueError('batch_size must be at least 1')

    original_total = len(symbols)
    skipped = []
    listed_existing = (
        load_skip_existing_list(skip_existing_list)
        if skip_existing_list is not None
        else set()
    )
    if skip_existing or skip_existing_list is not None:
        remaining = []
        for symbol in symbols:
            if symbol in listed_existing or (history_dir / f'{symbol}.parquet').exists():
                skipped.append(symbol)
            else:
                remaining.append(symbol)
        symbols = remaining

    downloaded = []
    unchanged = []
    failed = {}
    total = len(symbols)
    if skipped:
        print(f'Skipping {len(skipped)} symbols with existing history/1d files', flush=True)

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
        'skipped': skipped,
        'attempted': total,
        'total': original_total,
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
        help='Explicit symbols to download (default: all US stocks, global indexes, ETFs, crypto, FX, bonds, and futures)',
    )
    parser.add_argument(
        '--tickers-file', type=Path,
        help='SEC JSON or newline/CSV ticker file to use instead of the default universe',
    )
    parser.add_argument('--output-root', type=Path, default=ROOT)
    parser.add_argument(
        '--skip-existing', action='store_true',
        help='Skip symbols that already have a history/1d parquet file',
    )
    parser.add_argument(
        '--skip-existing-list', type=Path,
        help='Newline/CSV file of symbols to skip even if their files are not checked out',
    )
    parser.add_argument('--no-stocks', action='store_true',
                        help='Exclude US stocks from the default universe')
    parser.add_argument('--no-indexes', action='store_true',
                        help='Exclude global indexes from the default universe')
    parser.add_argument('--no-etfs', action='store_true',
                        help='Exclude major ETFs from the default universe')
    parser.add_argument('--no-crypto', action='store_true',
                        help='Exclude cryptocurrencies from the default universe')
    parser.add_argument('--no-forex', action='store_true',
                        help='Exclude forex pairs from the default universe')
    parser.add_argument('--no-bonds', action='store_true',
                        help='Exclude bonds and treasury futures from the default universe')
    parser.add_argument('--no-futures', action='store_true',
                        help='Exclude commodity and index futures from the default universe')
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
        symbols = fetch_universe_tickers(
            include_stocks=not args.no_stocks,
            include_indexes=not args.no_indexes,
            include_etfs=not args.no_etfs,
            include_crypto=not args.no_crypto,
            include_forex=not args.no_forex,
            include_bonds=not args.no_bonds,
            include_futures=not args.no_futures,
        )

    if args.limit is not None:
        symbols = symbols[:max(0, args.limit)]
    if not symbols:
        raise SystemExit('No ticker symbols to download')

    history_dir = args.output_root / 'history' / '1d'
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
        skip_existing=args.skip_existing,
        skip_existing_list=args.skip_existing_list,
    )

    print(
        f"Completed: {len(stats['downloaded'])} updated, "
        f"{len(stats['unchanged'])} unchanged, "
        f"{len(stats['failed'])} failed, "
        f"{len(stats['skipped'])} skipped"
    )
    if stats['failed']:
        examples = ', '.join(list(stats['failed'])[:20])
        suffix = '...' if len(stats['failed']) > 20 else ''
        print(f"Failed symbols: {examples}{suffix}")

    successful = len(stats['downloaded']) + len(stats['unchanged'])
    if stats['attempted'] > 0 and successful == 0:
        raise SystemExit('Downloads failed for all symbols')
    if args.fail_on_error and stats['failed']:
        raise SystemExit(f"Downloads failed for {len(stats['failed'])} symbols")
    return stats


if __name__ == '__main__':
    main()
