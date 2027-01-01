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


def test_symbol_normalization_supports_indexes_and_exchange_suffixes():
    assert download_1h.normalize_symbol('^gspc') == '^GSPC'
    assert download_1h.normalize_symbol('FTSEMIB.MI') == 'FTSEMIB.MI'
    assert download_1h.normalize_symbol('XU100.IS') == 'XU100.IS'
    assert download_1h.normalize_symbol('BRK.B') == 'BRK-B'
    for bad in ['', '../evil', 'BAD/SYMBOL', '^']:
        with pytest.raises(ValueError):
            download_1h.normalize_symbol(bad)


def test_universe_includes_stocks_global_indexes_and_major_etfs(monkeypatch):
    monkeypatch.setattr(download_1h, 'fetch_us_tickers', lambda **kw: ['AAPL', 'MSFT'])
    symbols = download_1h.fetch_universe_tickers()
    symbol_set = set(symbols)
    assert len(symbols) == len(symbol_set)
    assert {'AAPL', 'MSFT'} <= symbol_set
    assert {'^GSPC', '^DJI', '^IXIC', '^VIX', '^GDAXI', '^FTSE', '^N225',
            '^HSI', '^GSPTSE', '^BSESN', '^AXJO', 'FTSEMIB.MI'} <= symbol_set
    assert {'SPY', 'QQQ', 'DIA', 'IWM', 'VTI', 'VOO', 'IVV', 'GLD', 'SLV',
            'TLT', 'XLF', 'XLK', 'XLE', 'SMH', 'AGG', 'VEA', 'VWO'} <= symbol_set
    indexes_only = download_1h.fetch_universe_tickers(
        include_stocks=False, include_etfs=False
    )
    assert '^GSPC' in indexes_only and 'SPY' not in indexes_only
    etfs_only = download_1h.fetch_universe_tickers(
        include_stocks=False, include_indexes=False
    )
    assert 'SPY' in etfs_only and '^GSPC' not in etfs_only


def test_skip_existing_does_not_redownload_present_symbols(tmp_path, monkeypatch):
    history = tmp_path / 'history/1h'
    history.mkdir(parents=True)
    old_raw = price_frame(['AAPL'])
    from storage import normalize_prices, write_parquet
    write_parquet(normalize_prices(old_raw), history / 'AAPL.parquet')
    old_bytes = (history / 'AAPL.parquet').read_bytes()

    calls = []

    def fake_download(target, *args, **kwargs):
        calls.append(target)
        targets = [target] if isinstance(target, str) else list(target)
        return price_frame(targets)

    monkeypatch.setattr(download_1h.yf, 'download', fake_download)
    monkeypatch.setattr(download_1h.time, 'sleep', lambda _: None)
    stats = download_1h.download_symbols(
        ['AAPL', '^GSPC', 'SPY'], output_root=tmp_path, batch_size=2,
        sleep_between_batches=0, skip_existing=True,
    )
    assert stats['skipped'] == ['AAPL']
    assert sorted(stats['downloaded']) == ['SPY', '^GSPC']
    assert stats['failed'] == {}
    assert (history / 'AAPL.parquet').read_bytes() == old_bytes
    assert (history / '^GSPC.parquet').exists()
    assert (history / 'SPY.parquet').exists()
    assert 'AAPL' not in calls
    assert '^GSPC' in str(calls)

    # When everything is already present, skip-existing completes successfully
    # without invoking the provider.
    monkeypatch.setattr(
        download_1h.yf, 'download',
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError('should not download')),
    )
    stats = download_1h.main([
        '--tickers', 'AAPL', '--output-root', str(tmp_path), '--skip-existing',
    ])
    assert stats['skipped'] == ['AAPL']
    assert stats['attempted'] == 0


def test_skip_existing_list_skips_symbols_without_checkout(tmp_path, monkeypatch):
    skip_file = tmp_path / 'existing.txt'
    skip_file.write_text('aapl\n# comment\n^gspc\n\n')
    calls = []

    def fake_download(target, *args, **kwargs):
        calls.append(target)
        targets = [target] if isinstance(target, str) else list(target)
        return price_frame(targets)

    monkeypatch.setattr(download_1h.yf, 'download', fake_download)
    monkeypatch.setattr(download_1h.time, 'sleep', lambda _: None)
    stats = download_1h.download_symbols(
        ['AAPL', '^GSPC', 'SPY'], output_root=tmp_path, batch_size=2,
        sleep_between_batches=0, skip_existing_list=skip_file,
    )
    assert stats['skipped'] == ['AAPL', '^GSPC']
    assert stats['downloaded'] == ['SPY']
    assert stats['attempted'] == 1
    assert calls == ['SPY']
    assert not (tmp_path / 'history/1h/AAPL.parquet').exists()
    assert (tmp_path / 'history/1h/SPY.parquet').exists()

    monkeypatch.setattr(
        download_1h.yf, 'download',
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError('should not download')),
    )
    stats = download_1h.main([
        '--tickers', 'AAPL', '^GSPC', '--output-root', str(tmp_path),
        '--skip-existing-list', str(skip_file),
    ])
    assert stats['skipped'] == ['AAPL', '^GSPC']
    assert stats['attempted'] == 0


def test_1h_workflow_is_manual_and_updated():
    root = Path(__file__).resolve().parents[1]
    workflow = root / '.github/workflows/download_1h.yml'
    text = workflow.read_text()
    assert 'download_1h.py' in text
    assert 'history/1h' in text
    assert 'workflow_dispatch' in text
    assert 'skip_existing' in text
    assert '--skip-existing' in text
    assert '--skip-existing-list' in text
    assert 'sparse-checkout: .' in text
    assert 'git ls-tree -r --name-only HEAD history/1h' in text
    assert 'git sparse-checkout add history/1h' in text
    assert 'git add --sparse history/1h' in text
    assert 'python -m pytest' not in text
    assert 'schedule:' not in text
    assert 'cron:' not in text


def test_all_workflows_use_latest_actions_uv_and_python_315():
    workflows = list((Path(__file__).resolve().parents[1] / '.github/workflows').glob('*.*ml'))
    assert workflows
    for workflow in workflows:
        text = workflow.read_text()
        assert 'actions/checkout@v7' in text, workflow.name
        assert 'astral-sh/setup-uv@v10.4.2' in text, workflow.name
        assert 'python-version: \'3.15\'' in text, workflow.name
        assert 'uv pip install -r requirements.txt' in text, workflow.name
        assert 'actions/checkout@v6' not in text, workflow.name
        assert 'actions/setup-python@v6' not in text, workflow.name
        assert 'python -m pip install' not in text, workflow.name
        assert 'sparse-checkout:' in text, workflow.name
        if workflow.name != 'tests.yml':
            assert 'git pull --rebase origin main' in text, workflow.name
            assert 'git add --sparse' in text, workflow.name
            assert 'python -m pytest' not in text, workflow.name
        else:
            assert 'python -m pytest -q' in text, workflow.name
            assert 'tests/live_smoke.py' in text, workflow.name
