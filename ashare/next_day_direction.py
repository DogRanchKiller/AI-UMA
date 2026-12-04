"""个股收盘后方向研究。仅使用调用方已核实并传入的沪深300交易日历。"""
import numpy as np
import pandas as pd

from .selection import market_regime_hysteresis


WINDOW = 756
TEST_WINDOW = 252
MIN_SAMPLE = 30
MIN_TEST = 10
FIELDS = ['open', 'high', 'low', 'close', 'volume', 'adj_factor']
LIMIT = '历史仅覆盖该股已上市且有有效报价的交易日，受当前选股及缺失样本限制。'


def _sessions(frame, day):
    if not isinstance(frame, pd.DataFrame) or not isinstance(frame.index, pd.DatetimeIndex):
        raise ValueError('需要按交易日索引的日线表')
    if frame.index.tz is not None or frame.index.hasnans:
        raise ValueError('日线日期无效')
    past = frame.loc[frame.index <= day]
    if (not past.index.is_unique or not past.index.is_monotonic_increasing
            or not past.index.equals(past.index.normalize()) or not past.columns.is_unique
            or not set(FIELDS).issubset(past.columns)):
        raise ValueError('日线字段或交易日顺序不完整')
    return past[FIELDS].apply(pd.to_numeric, errors='coerce').astype(float)


def _valid(frame):
    return (np.isfinite(frame).all(axis=1) & frame.gt(0).all(axis=1)
            & frame.low.le(frame[['open', 'close']].min(axis=1))
            & frame.high.ge(frame[['open', 'close']].max(axis=1)))


def estimate_direction(bars, benchmark, as_of, cfg) -> dict:
    """估计下一交易日原价收盘严格上涨的历史频率。平盘计未涨，跨因子标签剔除。

    最近756个已实现的指数交易日对构成窗口，同趋势且同市场开关为条件组。
    最后252日逐日以此前已实现标签的频率预测，当日收盘已知前一日标签。
    两个预测器只在同一批条件组测试日计分，均方概率误差越低越好。
    """
    out = dict(status='missing_data', evidence_status='unavailable', as_of=None,
               target='下一交易日原价收盘严格高于当日收盘（收盘到收盘）',
               window_sessions=WINDOW, test_sessions=TEST_WINDOW, min_sample=MIN_SAMPLE, min_test=MIN_TEST,
               trend_strong=None, market_gate=None, up_count=0, sample_count=0, up_rate=None,
               baseline_up_count=0, baseline_count=0, baseline_rate=None, oos_count=0, brier=None,
               baseline_brier=None, improves_baseline=None, note=LIMIT)
    try:
        day = pd.Timestamp(as_of)
        if pd.isna(day) or day.tz is not None or day != day.normalize():
            raise ValueError('截至日须为交易日期')
        out['as_of'] = day.date().isoformat()
        if (not cfg.use_regime_filter or cfg.regime_mode != 'hysteresis'
                or not isinstance(cfg.regime_ma, (int, np.integer)) or cfg.regime_ma < 10
                or not np.isfinite([cfg.regime_enter, cfg.regime_exit]).all()):
            raise ValueError('需要有效的迟滞市场开关配置')
        index = _sessions(benchmark, day)
        if day not in index.index or not _valid(index).all() or not index.adj_factor.eq(1).all():
            raise ValueError('截至日或基准日线不完整')
        stock = _sessions(bars, day)
        if not stock.index.intersection(index.index).equals(stock.loc[index.index[0]:].index):
            raise ValueError('个股报价与基准交易日历不一致')
        stock = stock.reindex(index.index)
    except (ValueError, TypeError) as exc:
        out['note'] = str(exc)
        return out

    valid = _valid(stock)
    adjusted = (stock.close * stock.adj_factor).where(valid)
    known = adjusted.rolling(21).count().eq(21) & (np.arange(len(index)) >= cfg.regime_ma - 1)
    if not known.iloc[-1]:
        out['note'] = '截至日趋势或市场开关所需行情不足。' + LIMIT
        return out
    strong = ((adjusted - adjusted.rolling(20).mean() > 1e-10 * stock.adj_factor)
              & adjusted.gt(adjusted.shift(5)) & adjusted.gt(adjusted.shift(20)))
    gate = market_regime_hysteresis(index.close, cfg.regime_ma, cfg.regime_enter, cfg.regime_exit)
    out.update(trend_strong=bool(strong.iloc[-1]), market_gate=bool(gate.iloc[-1]))
    same = known & strong.eq(out['trend_strong']) & gate.eq(out['market_gate'])
    endpoints = valid & valid.shift(-1, fill_value=False) & stock.adj_factor.eq(stock.adj_factor.shift(-1))
    labels = stock.close.shift(-1).gt(stock.close).astype(float).where(endpoints).iloc[:-1].tail(WINDOW)
    conditional = labels.where(same.reindex(labels.index))
    out.update(up_count=int(conditional.sum()), sample_count=int(conditional.count()),
               baseline_up_count=int(labels.sum()), baseline_count=int(labels.count()))
    if out['baseline_count']:
        out['baseline_rate'] = float(labels.mean())
    if out['sample_count'] < MIN_SAMPLE:
        out.update(status='insufficient_samples', evidence_status='insufficient_samples',
                   note=f'同条件样本不足{MIN_SAMPLE}。' + LIMIT)
        return out

    out.update(status='ok', up_rate=float(conditional.mean()))
    # 测试日收盘只可使用昨天及更早的已实现标签。
    prediction = conditional.expanding(min_periods=MIN_SAMPLE).mean().shift(1)
    baseline = labels.expanding(min_periods=MIN_SAMPLE).mean().shift(1)
    test = conditional.notna() & prediction.notna() & baseline.notna()
    dates = test.tail(TEST_WINDOW).loc[lambda mask: mask].index
    out['oos_count'] = len(dates)
    if len(dates) < MIN_TEST:
        out.update(evidence_status='insufficient_oos', note=f'可比较的样本外测试日不足{MIN_TEST}。' + LIMIT)
        return out
    out['brier'] = float((prediction[dates] - labels[dates]).pow(2).mean())
    out['baseline_brier'] = float((baseline[dates] - labels[dates]).pow(2).mean())
    improved = out['brier'] < out['baseline_brier']
    out.update(improves_baseline=improved, evidence_status='oos_improved' if improved else 'no_oos_improvement',
               note=('本次样本外误差低于基线。' if improved else '本次样本外误差未优于基线。') + LIMIT)
    return out
