"""事后诊断六项合用的停滞。单仓观察，虚拟交易不改变研究账户权益。"""
from pathlib import Path
import sys

import pandas as pd

from . import evo_r12 as r
from .evo_r12_audit import round_half_up


def trial(px,signals,dates,watch):
    book = r.m.schedule(r.Signal(*(getattr(x,k) for k in r.Signal.__dataclass_fields__))
                        for x in signals.itertuples() if x.keep)
    cash = peak = r.CAP
    level = losses = wins = 0
    pause = ''
    position = None
    orders,ledger = [],[]
    for day in dates:
        t = px.days.index(day)
        mv = 0
        if position:
            s,row = position['s'],position['row']
            if t==position['start']:
                qty,price,why = r.m.r.r1.buy(px,s.i,t,s.j,'B' if s.key=='E1' else 'C',row['budget'])
                row.update(day=day,qty=qty,entry=price,reason=why)
                if why:
                    position = None
                else:
                    cost = r.m.fee(qty*price,10)
                    if not row['shadow']:
                        cash -= qty*price+cost
                    row.update(credit=0,buy_fee=cost,reserved=row['risk'])
                    position.update(entry=price,mark=price,pending='')
            if position:
                delta,value,_,_ = r.m.advance(px,t,position,10,False)
                if not row['shadow']:
                    cash += delta
                    mv = value
                if not value:
                    position = None
                    pnl = row['pnl']
                    if row['shadow']:
                        wins = wins+1 if pnl>0 else 0
                        if wins==2:
                            losses = wins = level = 0
                            row['resume'] = True
                    else:
                        losses = losses+1 if pnl<0 else 0
                        level = max(0,level-1) if pnl>0 else max(level,int(losses>=3)+int(losses>=5))
        equity = cash+mv
        peak = max(peak,equity)
        if not pause and equity*100<=peak*93:
            pause = day
        ledger.append(dict(day=day,cash=cash,equity=equity,level=level,drawdown=100*(1-equity/peak)))
        # 原双席位账户在卖出当晚仍有空席可安排次日委托。
        if pause or position:
            continue
        shadow = watch and level==2
        for s in book.get(t,()):
            row,_ = r.plan(s,'六项合用',equity,cash,0,0 if shadow else level,10)
            if row:
                row.update(signal=day,key=s.key,code=px.codes[s.j],horizon=10 if s.key=='E1' else 3,
                           shadow=shadow,resume=False)
                orders.append(row)
                position = dict(s=s,row=row,start=t+1)
                break
    assert not position
    o,g = pd.DataFrame(orders),pd.DataFrame(ledger)
    done = o[o.qty.gt(0)]
    for x in done.itertuples():
        fees = sum(max(500,round_half_up(v,15))+round_half_up(v,10) for v in (x.qty*x.entry,x.qty*x.sale))
        assert x.pnl==x.qty*(x.sale-x.entry)+x.credit-fees and x.risk<=x.equity//100
        if x.shadow:
            assert g.loc[g.day.between(x.signal,x.end),'equity'].eq(x.equity).all()
    assert cash==r.CAP+done.loc[~done.shadow,'pnl'].sum()
    return o,g,pause


def run(dest):
    out = dest/'恢复复核'
    out.mkdir()
    r.m.r.r1.save(out/'说明.json',dict(created=r.datetime.now().astimezone().isoformat(),
        code=r.m.r.r1.digest(Path(__file__)),base=r.m.r.r1.digest(dest/'results.json'),
        rule='事后单仓对照。五连亏后只做虚拟观察，按当前权益的常态预算试算，连续两笔虚拟净盈利后清零降仓状态。四压力与统计检验不纳入本次诊断。'))
    stats = []
    for source,labels in [(r.m.r.r2.history.ROOT,r.m.LABELS[:4]),(r.m.r.r6.OLD/'holdout',r.m.LABELS[4:])]:
        px = r.m.r.r1.Panel(*r.m.r.r2.history.load_bars(source))
        for label in labels:
            signals = pd.read_csv(dest/f'{label}信号.csv')
            ref = pd.read_csv(dest/f'{label}权益.csv')
            for watch in (False,True):
                o,g,pause = trial(px,signals,ref.day.tolist(),watch)
                if not watch:
                    assert g.equity.equals(ref['六项合用'])
                    control = g
                    first = next((i+1 for i,v in enumerate(g.level) if v==2),len(g))
                else:
                    pd.testing.assert_series_equal(control.equity.iloc[:first],g.equity.iloc[:first])
                done = o[o.qty.gt(0)]
                st = dict(label=label,watch=watch,n=int((~done.shadow).sum()),virtual=int(done.shadow.sum()),
                          resume=int(done.resume.sum()),end=int(g.equity.iloc[-1]),net=100*(g.equity.iloc[-1]/r.CAP-1),
                          drawdown=g.drawdown.max(),pause=pause)
                stats.append(st)
                if watch:
                    o.to_csv(out/f'{label}订单.csv',index=False,encoding='utf-8-sig')
                    g.to_csv(out/f'{label}资金.csv',index=False,encoding='utf-8-sig')
        del px
    table = pd.DataFrame(stats)
    table.to_csv(out/'对照.csv',index=False,encoding='utf-8-sig')
    print(table.to_string(index=False))


if __name__=='__main__':
    run(Path(sys.argv[1]))
