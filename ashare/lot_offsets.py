"""按三组季末月份平移低波策略，检查事后单股贡献。"""
import pandas as pd

from . import lot_study as lots, rank_audit


def evaluate():
    plans, results, trades = [], [], []
    for shift in range(3):
        market, _ = rank_audit.load_market(True, month_shift=shift)
        _, low = rank_audit.simulate(market,'低波30',False,rank_audit.FEE)
        del market
        low = low[low.signal >= '2020-03-31']
        schedule, targets, sectors = lots.plans(low)
        if shift == 0:
            saved = pd.read_csv(lots.OUT/'plans.csv')
            assert targets[['signal','method','code']].equals(saved[['signal','method','code']])
        plans.append(targets.assign(shift=shift))
        start = low.signal.min()
        dates, quotes, retired = lots.load_stocks(set(targets.code),start)
        lots.load_funds(dates,quotes)
        selected = schedule[lots.STOCKS[2]]
        # 剔除单股的情形仅用于归因，不重新挑另一只股票补位。
        excluded = {day:[c for c in codes if c!='sh600056'] for day,codes in selected.items()}
        variants = {lots.STOCKS[2]: selected, '剔除单股留现金': excluded,
                    **{k:schedule[k] for k in lots.FUNDS}}
        for name, plan in variants.items():
            daily, ledger = lots.replay(dates,quotes,retired,plan,etf=name in lots.FUNDS,
                                        slots=5 if name not in lots.FUNDS else None)
            summary = rank_audit.summarize(daily.assign(gross=daily.nav),start)
            results.append(summary[['period','first','last','cagr','net','drawdown']].assign(method=name,shift=shift))
            trades.append(ledger.assign(method=name,shift=shift))
        del quotes
    out = lots.OUT/'offsets'
    out.mkdir(exist_ok=True)
    for label, frames in [('plans',plans),('returns',results),('trades',trades)]:
        pd.concat(frames).to_csv(out/f'{label}.csv',index=False,encoding='utf-8-sig')
    lines = ['# 分行业低波五只换调仓月份', '',
             '沿用低波前 30 中每行业只取一只、共五只的规则。每组三个月调仓一次，从首次信号次日开始，两万元整手，按各自起点重算 ETF。每组截至 2026-12-11，开头和最后一期长度不同。分段沿用原有持仓。', '',
             '另将事后发现的 sh600056 对应预算留现金，保留每季五份预算，不补位。这个反事实只检验单只股票的影响。', '',
             '|调仓月末|方法|首个交易日|年化|最大回撤|2023 起年化|','|---|---|---|---:|---:|---:|']
    for frame in results:
        r = frame.set_index('period')
        first = r.loc['全期']
        group = ('3、6、9、12','4、7、10、1','5、8、11、2')[first['shift']]
        lines.append(f"|{group}|{first.method}|{first['first']}|{first.cagr:.2%}|{first.drawdown:.2%}|{r.loc['2023起','cagr']:.2%}|")
    (out/'报告.md').write_text('\n'.join(lines)+'\n',encoding='utf8')


if __name__=='__main__':
    evaluate()
