"""Live integration check: download max daily AAPL history, compress, and verify."""
import sys
import tempfile
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from storage import normalize_prices, read_prices, write_parquet

SYMBOL = 'AAPL'
PERIOD = 'max'
INTERVAL = '1d'
COMPRESSION_LEVEL = 17
MIN_ROWS = 1000
MIN_YEARS = 10


def download_and_check(output_root=None):
    with tempfile.TemporaryDirectory() as default_root:
        root = Path(output_root) if output_root is not None else Path(default_root)
        root.mkdir(parents=True, exist_ok=True)
        raw = yf.download(
            SYMBOL,
            period=PERIOD,
            interval=INTERVAL,
            auto_adjust=True,
            ignore_tz=False,
            progress=False,
            threads=False,
            timeout=30,
        )
        if raw is None or raw.empty:
            raise RuntimeError('Live download returned no rows')
        data = normalize_prices(raw)
        if len(data) < MIN_ROWS:
            raise RuntimeError(f'Expected max-history data, got only {len(data)} rows')
        span = data.Datetime.iloc[-1] - data.Datetime.iloc[0]
        if span < pd.Timedelta(days=365 * MIN_YEARS):
            raise RuntimeError(f'Expected max-history span, got {span}')

        destination = root / f'{SYMBOL}_{INTERVAL}.parquet'
        write_parquet(data, destination, compression_level=COMPRESSION_LEVEL)
        metadata = pq.ParquetFile(destination).metadata
        compressions = {
            metadata.row_group(row).column(column).compression
            for row in range(metadata.num_row_groups)
            for column in range(metadata.num_columns)
        }
        if compressions != {'ZSTD'}:
            raise RuntimeError(f'Expected ZSTD compression, got {compressions}')
        loaded = read_prices(destination)
        pd.testing.assert_frame_equal(loaded, data)
        print(
            f'{SYMBOL} {INTERVAL}: {len(data)} rows '
            f'({data.Datetime.iloc[0]} to {data.Datetime.iloc[-1]}), '
            f'ZSTD-compressed to {destination.stat().st_size} bytes and verified'
        )


if __name__ == '__main__':
    download_and_check()
