"""从 R15 订单与信号核验策略执行，复用原始日线资金复算。"""
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r14_audit, evo_r15 as r


def audit(dest):
    evo_r14_audit.audit(dest)
    checks = []
    for label in r.m.LABELS:
        orders = pd.read_csv(dest/f'{label}订单.csv')
        signals = pd.read_csv(dest/f'{label}信号.csv')
        days = pd.read_csv(dest/f'{label}权益.csv').day
        index = dict(zip(days,days.index))
        table = orders.merge(signals[signals.keep],on=['signal','code','key'],how='left',
                             suffixes=('','_ref'),validate='many_to_one')
        assert table.keep.eq(True).all() and table.strong.eq(table.strong_ref).all()
        rules = table['mode'].map(r.MODES)
        assert rules.notna().all() and rules.eq(table.rules.fillna('')).all()
        strong = table.strong
        dip = rules.str.contains('L') & strong & table.key.eq('C2')
        tight = rules.str.contains('U') & strong
        assert table.limit.eq(np.where(dip,table.dip,table.limit_ref)).all()
        bp = np.select([dip & tight,dip,tight],[table.dip_tight,table.dip_bp,table.tight],default=table.distance)
        assert table.bp.eq(bp).all() and table.bp.between(300,700).all()
        assert (table.risk*100<=table.equity).all()
        gated = (rules.str.contains('R') & ~table.recovered) | (rules.str.contains('G') & ~strong & table.fading)
        assert not ((~strong & rules.str.contains('S')) | (table.streak_before.ge(3) & gated)).any()
        extended = table.extended.notna()
        horizon = np.where(table.key=='C2',3,10)
        assert table.horizon.eq(horizon+5*extended).all()
        allowed = rules.str.contains('T') | (rules.str.contains('H') & strong)
        decision = table.extended.map(index)
        timely = decision.eq(table.day.map(index)+horizon-1) & table.end.map(index).gt(decision)
        assert (~extended | (allowed & timely)).all()
        ledger = pd.read_csv(dest/f'{label}资金.csv',usecols=['mode','case','day','streak'])
        matched = orders.merge(ledger.rename(columns={'day':'signal'}),on=['mode','case','signal'],
                               how='left',validate='many_to_one')
        assert matched.streak_before.eq(matched.streak).all()
        for (name,case),g in table.groupby(['mode','case']):
            checks.append(dict(label=label,mode=name,case=case,orders=len(g),fills=g.qty.gt(0).sum(),
                extended=g.extended.notna().sum(),ma_exit=g.reason.eq('延长破线').sum(),
                defensive=g.reason.eq('回本保护').sum(),peak_risk=100*(g.risk/g.equity).max(),
                over_plan=g.excess.gt(0).sum(),over_1pct=(-100*g.pnl>g.equity).sum(),
                worst_pct=100*(g.pnl/g.equity).min()))
    risk = pd.DataFrame(checks)
    risk.to_csv(dest/'执行与风险.csv',index=False,encoding='utf-8-sig')
    trades = pd.read_csv(dest/'交易归因.csv')
    pairs = trades[trades.label=='连续'].groupby(['mode','_merge']).delta.agg(['size','sum'])
    pairs.to_csv(dest/'共同与替换.csv',encoding='utf-8-sig')
    print('核验账户、委托、成交、最大计划风险百分比',len(risk),risk.orders.sum(),risk.fills.sum(),risk.peak_risk.max())


if __name__=='__main__':
    audit(Path(sys.argv[1]))
