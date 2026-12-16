"""按当时可见的最新报告期与过去一年已除息事件计算质量、红利和低波组合。"""
import pandas as pd

from . import lot_study as lots, rank_audit
from .factor_panel import ROOT, FACTORS
from .factor_study import run


OUT = ROOT / 'income'
ITEMS = {
    'vol60': FACTORS['vol60'],
    'roe': ('年报 ROE', '最新可用完整年报的平均净资产收益率，保留负值'),
    'yield': ('已见股息率', '过去 365 日已除息的税前每股现金之和除以当日未复权收盘价'),
    'quality': ('低波加质量', '低波和年报 ROE 的月末百分位各半'),
    'income': ('红利加低波', '已见股息率和低波的月末百分位各半'),
    'combined': ('红利低波质量', '已见股息率、低波和年报 ROE 的月末百分位各占三分之一'),
}


def visible(signals, records):
    reports = records.copy()
    reports['published'] = pd.to_datetime(reports.published)
    reports['period'] = pd.to_datetime(reports.period)
    if (reports.published <= reports.period).any() or reports.duplicated(['code','period','published']).any():
        raise ValueError('财报披露时间或主键错误')
    reports = reports.sort_values(['published','code','period'])
    # 旧期补发或修订不应盖住已经披露的新季度。
    latest = reports[reports.period == reports.groupby('code').period.cummax()]
    grid = signals.index.to_frame(index=False)
    grid['asof'] = pd.to_datetime(grid.date)
    merged = pd.merge_asof(grid.sort_values('asof'),latest,by='code',left_on='asof',right_on='published',
                           allow_exact_matches=False, tolerance=pd.Timedelta(days=365))
    return merged.set_index(['date','code']).reindex(signals.index)


def yield_ttm(signals, events):
    payouts = events[['code','ex_date','cash']].copy()
    payouts['ex_date'] = pd.to_datetime(payouts.ex_date)
    if payouts.cash.isna().any() or (payouts.cash <= 0).any():
        raise ValueError('派息事件需有正的每股现金金额')
    payouts = payouts.groupby(['ex_date','code'],as_index=False).cash.sum()
    payouts['total'] = payouts.groupby('code').cash.cumsum()
    grid = signals.index.to_frame(index=False)
    grid['asof'] = pd.to_datetime(grid.date)
    grid = grid.sort_values('asof')
    totals = []
    for k in (0,365):
        joined = pd.merge_asof(grid.assign(day=grid['asof']-pd.Timedelta(days=k)),payouts,by='code',
                               left_on='day',right_on='ex_date')
        totals.append(joined.set_index(['date','code']).total.fillna(0))
    cash = totals[0]-totals[1]
    return cash.where(cash>1e-9)/signals.price


def combine(frame, keys):
    data = frame.dropna(subset=keys).copy()
    ranks = data[keys].groupby(level='date').rank(pct=True)
    data['combined'] = ranks.mean(axis=1)
    return data


def build():
    x = pd.read_parquet(ROOT/'panel'/'signals.parquet', columns=['price','sector','size','vol60']).loc['2020-01-01':].copy()
    reports = pd.read_csv(ROOT/'quality'/'visible.csv.gz', usecols=['code','published','period','roe'])
    # ROE 是年内累计值，统一只比较年报。
    annual = visible(x, reports[reports.period.str.endswith('-12-31')])
    x[['period','published','roe']] = annual[['period','published','roe']]
    x['yield'] = yield_ttm(x, pd.read_csv(ROOT/'dividends'/'events.csv.gz'))
    common = combine(x, ['vol60','roe','yield'])
    common['quality'] = combine(common, ['vol60','roe']).combined
    common['income'] = combine(common, ['vol60','yield']).combined
    coverage = x.groupby('date')[['price','roe','yield']].count()
    coverage['common'] = common.groupby('date').size()
    coverage['industry'] = common.groupby('date').sector.count()
    OUT.mkdir(parents=True, exist_ok=True)
    coverage.to_csv(OUT/'coverage.csv',encoding='utf-8-sig')
    common.to_parquet(OUT/'signals.parquet')
    note = (f'2020 年 1 月起至 {lots.END}，合格主板股票月 {len(x):,} 个，其中 {len(common):,} 个同时有低波、年报 ROE 和过去 365 天已观察到的正现金分红。六种方法只在这组共同样本内比较。早段从 2020 年开始。'
            '采用观察日前 365 日内披露的最新完整年报，披露当日不使用。无分红记录留空。原始财报可能事后重述，现金分红可能漏项或跨送转，每股口径未还原。'
            '沿用主板面板次日开盘、买不进留现金、卖出受限按收盘估值和摘牌归零的规则，往返成本 0.30%，双费 0.60%。20 日窗口部分重叠。')
    run(common, ITEMS, OUT, note)
    return common


def targets(common):
    rows = []
    known = common.dropna(subset=['sector']).reset_index()
    for day, frame in known[known.date >= '2020-03-31'].groupby('date'):
        for key, (name, _) in ITEMS.items():
            ranked = frame.sort_values([key,'code'], ascending=[False,True])
            selected = ranked.drop_duplicates('sector').head(5)
            if len(selected) < 5:
                raise ValueError(f'{day} 可用行业不足五个')
            rows.append(selected[['date','code','sector','price',key]].rename(columns={key:'score'}).assign(
                method=name, shift=int(day[5:7])%3))
    return pd.concat(rows,ignore_index=True)


def rolling(dates, quotes, retired, schedules):
    ends = {day[:7]:i for i,day in enumerate(dates[:-1]) if day[:7] != dates[i+1][:7]}
    rows = []
    for signal in sorted(next(iter(schedules.values()))):
        stop = ends.get(str(pd.Period(signal, freq='M') + 36))
        if stop is None:
            continue
        window = dates[dates.index(signal):stop+1]
        for name, plan in schedules.items():
            for stress in (1,2):
                daily, _ = lots.replay(window,quotes,retired,plan,etf=name in lots.FUNDS,stress=stress)
                curve = pd.concat([pd.Series([1.]),daily.nav],ignore_index=True)
                rows.append(dict(signal=signal,first=window[1],last=window[-1],method=name,stress=stress,
                                 net=curve.iloc[-1]-1,drawdown=(curve/curve.cummax()-1).min()))
    return pd.DataFrame(rows)


def payout_check(ledger):
    events = pd.read_csv(ROOT/'dividends'/'events.csv.gz',parse_dates=['ex_date'])
    events = events.rename(columns={'ex_date':'date','cash':'per_share'}).sort_values('date')
    subset = ledger[(ledger.method == ITEMS['income'][0]) & (ledger.stress == 1)].copy()
    subset['date'] = pd.to_datetime(subset.date)
    checks = []
    for shift, group in subset.groupby('shift'):
        # 除息当日开盘成交不改变本次派息资格。
        positions = group.dropna(subset=['holding'])[['date','code','holding']].sort_values('date')
        held = pd.merge_asof(events,positions,by='code',on='date',allow_exact_matches=False)
        estimated = group[group.event=='除权差额待入账'][['date','code','shares','dividend']]
        matched = held[held.holding>0].merge(estimated,on=['date','code'],how='outer',validate='1:1')
        matched['observed'] = matched.per_share * matched.holding
        checks.append(matched.assign(shift=shift))
    return pd.concat(checks,ignore_index=True)


def accounts(common):
    plans = targets(common)
    dates, quotes, retired = lots.load_stocks(set(plans.code), plans.date.min())
    lots.load_funds(dates, quotes)
    results, trades, curves, windows = [], [], [], []
    for shift, group in plans.groupby('shift'):
        days = dates[dates.index(group.date.min()):]
        schedules = {name: batch.groupby('date').code.agg(list).to_dict() for name,batch in group.groupby('method')}
        for name, code in lots.FUNDS.items():
            schedules[name] = {d:[code] for d in group.date.unique()}
        windows.append(rolling(days, quotes, retired, schedules))
        for name, plan in schedules.items():
            for stress in (1,2):
                daily, ledger = lots.replay(days,quotes,retired,plan,etf=name in lots.FUNDS,stress=stress)
                info = dict(method=name,shift=shift,stress=stress)
                curves.append(daily.assign(**info))
                trades.append(ledger.assign(**info))
                stats = rank_audit.summarize(daily.assign(gross=daily.nav),days[0])
                results.append(stats[['period','first','last','cagr','net','drawdown','avg_held','fees']].assign(**info))
    summary = pd.concat(results,ignore_index=True)
    starts = pd.concat(windows,ignore_index=True).sort_values('signal')
    ledger = pd.concat(trades,ignore_index=True)
    check = payout_check(ledger)
    for name, frame in [('plans',plans),('daily',pd.concat(curves)),('trades',ledger),('returns',summary),
                        ('rolling',starts),('payout_check',check)]:
        frame.to_csv(OUT/f'{name}.csv',index=False,encoding='utf-8-sig')
    lines = ['# 两万元季度整手复测', '',
             '在[共同样本](报告.md)中只取当时行业已知的股票。按各项从高到低排序，同分按代码，依次取五个不同行业的第一只。季度末、后移一个月和后移两个月各自独立起投，每组三个月调仓一次。', '',
             '股票与两只 ETF 均按[整手账户规则](../lots/summary.md)计算。信号收盘定预算，次日开盘成交，买不进留现金，期末按收盘估值。股票权益仍用除权差额估算，股息率只用于选股，不重复计入收益。2023 起沿用原仓位，双费按加倍费用和滑点重新成交。', '',
             '本次按月末面板的一年上市门槛，另要求有近期年报及正派息记录。与上轮三年上市门槛、从低波 30 只中挑选的组合有别。', '',
             '|首个交易日|方法|期末元|年化|最大回撤|2023 起年化|双费年化|平均持股数|',
             '|---|---|---:|---:|---:|---:|---:|---:|']
    for (_, name), frame in summary.groupby(['shift','method'],sort=False):
        s = frame.set_index(['stress','period'])
        full, recent, stress = s.loc[1,'全期'], s.loc[1,'2023起'], s.loc[2,'全期']
        lines.append(f"|{full['first']}|{name}|{lots.CAPITAL*(1+full.net):,.0f}|{full.cagr:.2%}|{full.drawdown:.2%}|{recent.cagr:.2%}|{stress.cagr:.2%}|{full.avg_held:.1f}|")
    lines += ['', '## 每月重新投入两万元，持有三年', '',
              '从每个月末发出首次信号，下一交易日开盘入场。每次从空仓开始，每三个月调仓，至第 36 个月末收盘估值。各窗口高度重叠。下表比较三年累计收益，差值为策略减同期 ETF，单位为百分点。', '',
              '|方法|基准|领先次数|差值中位数|最差差值|最差起投日|回撤较小次数|双费领先次数|',
              '|---|---|---:|---:|---:|---|---:|---:|']
    panels = starts.pivot(index='first',columns=['stress','method'],values=['net','drawdown'])
    for name, _ in ITEMS.values():
        for fund in lots.FUNDS:
            gap = panels['net',1,name] - panels['net',1,fund]
            smaller = panels['drawdown',1,name] > panels['drawdown',1,fund]
            wins = panels['net',2,name] > panels['net',2,fund]
            lines.append(f'|{name}|{fund}|{(gap>0).sum()}/{len(gap)}|{100*gap.median():+.2f}|{100*gap.min():+.2f}|{gap.idxmin()}|{smaller.sum()}|{wins.sum()}|')
    lines += ['', '## 红利加低波的权益核对', '',
              '从三组全期标准费用账户的成交记录还原除息日前的股数，和税前派息事件双向核对。只对日期、代码和股数都吻合的记录合计金额。实际到账时间与持有期红利税另有影响。', '',
              '|调仓后移月数|股数吻合/双方并集|除权差额估算元|税前派息元|', '|---:|---:|---:|---:|']
    for shift, group in check.groupby('shift'):
        match = group[group.holding == group.shares]
        lines.append(f'|{shift}|{len(match)}/{len(group)}|{match.dividend.sum():,.2f}|{match.observed.sum():,.2f}|')
    (OUT/'整手.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
    print(len(common),len(plans),len(summary))


if __name__ == '__main__':
    accounts(build())
