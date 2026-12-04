"""data/inbox 外部 CSV/Excel：只做并集，冲突整份拒收；写入仅在 tmp_path。"""
import sys
from pathlib import Path
from runpy import run_path

import pandas as pd
import pytest

from ashare import datasource as ds
from ashare import extdata as ed
from ashare import inbox
from ashare.config import Config

DAYS = ['2026-11-19', '2026-11-20', '2026-11-23']


def bars(days, px=10.0, factor=1.0, code='sh600795'):
    return pd.DataFrame({'date': days, 'open': px, 'high': px, 'low': px, 'close': px,
                         'volume': 100.0, 'amount': 100000.0, 'adj_factor': factor, 'code': code})


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ds, 'RAW_DIR', tmp_path / 'raw')
    monkeypatch.setattr(inbox, 'INBOX_DIR', tmp_path / 'inbox')
    for sub in ('bars', 'ext'):
        (tmp_path / 'inbox' / sub).mkdir(parents=True)
    return tmp_path / 'inbox'


def seed_cache(days, **kw):
    path = ds._cache_path('sh600795')
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = bars(days, **kw).assign(source='baostock')
    frame.to_csv(path, index=False)
    return path


def test_new_security_from_chinese_headers_in_shares_is_imported_as_lots(env):
    pd.DataFrame({'日期': DAYS, '开盘': 10, '最高': 10, '最低': 10, '收盘': 10,
                  '成交量(股)': 10000, '成交额(元)': 100000, '复权因子': 1}).to_csv(
        env / 'bars' / '600795.csv', index=False)
    rec = inbox.import_bars().iloc[0]
    assert (rec.code, rec.status, rec.added) == ('sh600795', 'imported', 3)
    cached = ds.load_cached('sh600795')
    assert cached.volume.eq(100).all() and pd.read_csv(ds._cache_path('sh600795')).source.eq('inbox').all()


def test_excel_keeps_leading_zero_code(env):
    pytest.importorskip('openpyxl')
    bars(DAYS, code='000001').to_excel(
        env / 'bars' / 'sz000001.xlsx', index=False)
    assert inbox.import_bars().iloc[0].code == 'sz000001'


def test_append_after_overlap_rescales_factor_and_never_changes_old_rows(env):
    path = seed_cache(DAYS[:2], factor=2.0)
    before = pd.read_csv(path)
    bars(DAYS, factor=1.0).drop(columns='code').to_csv(env / 'bars' / 'sh600795.csv', index=False)
    rec = inbox.import_bars().iloc[0]
    assert (rec.status, rec.added, rec.rows) == ('imported', 1, 3)
    after = pd.read_csv(path)
    pd.testing.assert_frame_equal(after.iloc[:2].reset_index(drop=True), before, check_dtype=False, check_like=True)
    assert after.adj_factor.iloc[-1] == 2.0 and after.source.iloc[-1] == 'inbox'


@pytest.mark.parametrize('mutate,reason', [
    (lambda f: f.assign(close=[10.0, 11.0, 10.0], high=11.0), 'close'),
    (lambda f: f.iloc[2:], '共同成交锚点'),
    (lambda f: f.drop(columns='amount'), '缺少列'),
    (lambda f: f.assign(date=['2026-11-20', '2026-11-21', '2026-11-23']), '周末'),
])
def test_conflicting_or_incomplete_file_is_rejected_and_cache_untouched(env, mutate, reason):
    path = seed_cache(DAYS[:2])
    before = path.read_bytes()
    mutate(bars(DAYS)).to_csv(env / 'bars' / 'sh600795.csv', index=False)
    rec = inbox.import_bars().iloc[0]
    assert rec.status == 'rejected' and reason in rec.detail
    assert path.read_bytes() == before


def test_code_column_must_match_file_name(env):
    bars(DAYS, code='sh600000').to_csv(env / 'bars' / 'sh600795.csv', index=False)
    assert inbox.import_bars().iloc[0].status == 'rejected'


def test_fully_overlapping_file_is_unchanged(env):
    path = seed_cache(DAYS)
    before = path.read_bytes()
    bars(DAYS).to_csv(env / 'bars' / 'sh600795.csv', index=False)
    assert inbox.import_bars().iloc[0].status == 'unchanged' and path.read_bytes() == before


def test_cli_inbox_is_offline_and_nonzero_on_rejection(env, monkeypatch):
    monkeypatch.setattr(ds, 'resolve_market_calendar', lambda *_: pytest.fail('inbox must not go online'))
    monkeypatch.setattr('ashare.config.INBOX_DIR', env)
    bars(DAYS).drop(columns='amount').to_csv(env / 'bars' / 'sh600795.csv', index=False)
    monkeypatch.setattr(sys, 'argv', ['01_fetch.py', '--inbox'])
    script = Path(__file__).resolve().parent.parent / 'scripts' / '01_fetch.py'
    with pytest.raises(SystemExit) as exit_:
        run_path(str(script), run_name='__main__')
    assert exit_.value.code == 1


HOLDER = pd.DataFrame({'code': ['sh600795'], 'report_date': ['20260930'], 'ann_date': [pd.Timestamp('2026-10-20')],
                       'holders': [1000.0], 'holder_chg_pct': [-5.0], 'avg_mv': [1e5]})


def test_ext_union_adds_new_rows_and_rejects_conflicting_file(env, monkeypatch):
    monkeypatch.setattr(ed, 'fetch_holder', lambda cfg, force=False: HOLDER.copy())
    pd.DataFrame({'code': ['600795', '000001'], 'report_date': ['2026-09-30', '2026-09-30'],
                  'ann_date': ['2026-10-20', '2026-10-25'], 'holders': [1000, 2000],
                  'holder_chg_pct': [-5, 3], 'avg_mv': [1e5, 2e5]}).to_csv(env / 'ext' / 'holder_a.csv', index=False)
    pd.DataFrame({'code': ['600795'], 'report_date': ['20260930'], 'ann_date': ['2026-10-20'],
                  'holders': [999], 'holder_chg_pct': [-5], 'avg_mv': [1e5]}).to_csv(
        env / 'ext' / 'holder_b.csv', index=False)
    out, errors = ed.load_ext('holder', Config())
    assert sorted(out.code) == ['sh600795', 'sz000001']
    assert len(errors) == 1 and errors[0].startswith('holder_b.csv') and 'holders' in errors[0]


def test_ext_forecast_rows_get_score_and_announcement_lag(env, monkeypatch):
    empty = pd.DataFrame(columns=['code', 'report_date', 'ann_date', 'fc_type', 'fc_amp', 'fc_score'])
    monkeypatch.setattr(ed, 'fetch_forecast', lambda cfg, force=False: empty)
    pd.DataFrame({'code': ['sh600795'], 'report_date': ['20261231'], 'ann_date': ['2026-11-20'],
                  'fc_type': ['预增'], 'fc_amp': [50]}).to_csv(env / 'ext' / 'forecast.csv', index=False)
    out, errors = ed.load_ext('forecast', Config())
    assert not errors and out.fc_score.tolist() == [2]
    daily = ed._to_daily(out, 'ann_date', ['fc_score'], pd.DatetimeIndex(DAYS))['fc_score']
    assert daily['sh600795'].isna().tolist()[:2] == [True, True] and daily['sh600795'].iloc[2] == 2
