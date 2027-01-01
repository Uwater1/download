from pathlib import Path
import json
import sys

import pandas as pd
import pyarrow.parquet as pq
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import download_1h
from storage import read_prices


def price_frame(symbols, dates=None, start='2026-06-01 13:30', periods=3):
    dates = dates if dates is not None else pd.date_range(start, periods=periods, freq='h', tz='UTC')
    columns = pd.MultiIndex.from_product(
        [['Open', 'High', 'Low', 'Close', 'Volume'], symbols]
    )
    data = {}
    for price in ['Open', 'High', 'Low', 'Close']:
        for symbol in symbols:
            data[(price, symbol)] = [1.0 + i for i in range(len(dates))]
    for symbol in symbols:
        data[('Volume', symbol)] = [10.0] * len(dates)
    index = pd.DatetimeIndex(dates, name='Datetime')
    return pd.DataFrame({col: data[col] for col in columns}, index=index)


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def read(self):
        return self.payload

    def close(self):
        pass


def test_parse_sec_payloads_and_normalize():
    exchange_payload = {
        'fields': ['cik', 'name', 'ticker', 'exchange'],
        'data': [[1, 'Apple', 'aapl', 'Nasdaq'], [2, 'Class B', 'BRK.B', 'NYSE'],
                 [3, 'Bad', 'BAD/1', 'OTC'], [4, 'Other', 'AAPL', 'Nasdaq']],
    }
    assert download_1h.tickers_from_sec_payload(exchange_payload) == ['AAPL', 'BRK-B']
    flat_payload = {'0': {'ticker': 'MSFT'}, '1': {'ticker': 'goog'}}
    assert download_1h.tickers_from_sec_payload(flat_payload) == ['GOOG', 'MSFT']


def test_fetch_sec_tickers_falls_back(monkeypatch):
    requests = []

    def fake_urlopen(request, timeout):
        requests.append(request)
        if 'company_tickers_exchange' in request.full_url:
            raise OSError('primary unavailable')
        return FakeResponse({'0': {'ticker': 'aapl'}, '1': {'ticker': 'msft'}})

    monkeypatch.delenv('SEC_USER_AGENT', raising=False)
    monkeypatch.setattr(download_1h.urllib.request, 'urlopen', fake_urlopen)
    assert download_1h.fetch_us_tickers() == ['AAPL', 'MSFT']
    assert len(requests) == 2
    assert requests[0].get_header('User-agent')


def test_1h_download_merges_and_uses_zstd_17(tmp_path, monkeypatch):
    raw = price_frame(['AAPL', 'MSFT'])
    # Simulate union-index all-NaN row for one symbol from a batched yfinance response.
    for column in ['Open', 'High', 'Low', 'Close', 'Volume']:
        raw.loc[raw.index[0], (column, 'MSFT')] = float('nan')
    monkeypatch.setattr(download_1h.yf, 'download', lambda *a, **kw: raw)
    monkeypatch.setattr(download_1h.time, 'sleep', lambda _: None)

    levels = []
    original_write = download_1h.write_parquet

    def spy_write(df, path, compression_level=None):
        levels.append(compression_level)
        return original_write(df, path, compression_level=compression_level)

    monkeypatch.setattr(download_1h, 'write_parquet', spy_write)

    old_time = pd.Timestamp('2025-01-02 14:30', tz='UTC')
    old = price_frame(['AAPL'], dates=pd.DatetimeIndex([old_time]))
    from storage import normalize_prices, write_parquet
    write_parquet(normalize_prices(old), tmp_path / 'history/1h/AAPL.parquet')

    stats = download_1h.download_symbols(
        ['AAPL', 'MSFT'], output_root=tmp_path, batch_size=2,
        sleep_between_batches=0, compression_level=17,
    )
    assert stats['failed'] == {}
    assert sorted(stats['downloaded']) == ['AAPL', 'MSFT']
    assert levels and all(level == 17 for level in levels)

    aapl = read_prices(tmp_path / 'history/1h/AAPL.parquet')
    msft = read_prices(tmp_path / 'history/1h/MSFT.parquet')
    assert len(aapl) == 4 and aapl.Datetime.iloc[0] == old_time
    assert len(msft) == 2 and not msft.isna().any().any()
    for symbol in ['AAPL', 'MSFT']:
        path = tmp_path / f'history/1h/{symbol}.parquet'
        assert pq.ParquetFile(path).metadata.row_group(0).column(0).compression == 'ZSTD'


def test_1h_download_partial_failure_and_all_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(download_1h.time, 'sleep', lambda _: None)
    raw = price_frame(['AAPL'])
    monkeypatch.setattr(download_1h.yf, 'download', lambda *a, **kw: raw)
    stats = download_1h.download_symbols(
        ['AAPL', 'MISSING'], output_root=tmp_path, batch_size=2,
        sleep_between_batches=0,
    )
    assert stats['downloaded'] == ['AAPL']
    assert list(stats['failed']) == ['MISSING']
    assert (tmp_path / 'history/1h/AAPL.parquet').exists()
    assert not (tmp_path / 'history/1h/MISSING.parquet').exists()

    monkeypatch.setattr(download_1h.yf, 'download', lambda *a, **kw: pd.DataFrame())
    monkeypatch.setattr(
        sys, 'argv',
        ['download_1h.py', '--tickers', 'NONE', '--output-root', str(tmp_path / 'empty')],
    )
    with pytest.raises(SystemExit, match='Downloads failed'):
        download_1h.main()


def test_1h_workflow_exists():
    workflow = Path(__file__).resolve().parents[1] / '.github/workflows/download_1h.yml'
    text = workflow.read_text()
    assert 'download_1h.py' in text
    assert 'history/1h' in text
    assert 'workflow_dispatch' in text
