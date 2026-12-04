"""全局配置。所有可调参数集中在此，便于回测对比。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
CACHE_DIR = DATA_DIR / "cache"
INBOX_DIR = DATA_DIR / "inbox"  # 用户放入的外部 CSV/Excel，见 docs/inbox.md
OUT_DIR = ROOT / "output"

for _d in (DATA_DIR, RAW_DIR, CACHE_DIR, OUT_DIR):
    _d.mkdir(parents=True, exist_ok=True)


@dataclass
class Config:
    # ---------- 取数 ----------
    start_date: str = "2019-01-01"      # 历史起点（留足因子预热）
    end_date: str = ""                  # 空 = 今天
    benchmark: str = "sh000300"         # 基准：沪深300
    start_year: int = 2020              # 外部数据（股东户数/业绩预告）起始年份

    # ---------- 股票池 ----------
    min_list_days: int = 250            # 上市满 250 个交易日后才可交易
    min_price: float = 2.0              # 剔除低价股
    min_amount_ma20: float = 3e7        # 20日均成交额下限（元），约 3000 万
    exclude_st: bool = True             # 剔除 ST / *ST
    exclude_star: bool = True           # 剔除科创板(688)，涨跌幅规则不同
    exclude_bse: bool = True            # 剔除北交所
    # 剔除创业板(300/301/302)。用户不交易创业板；旧回测约 31% 的持仓名额落在创业板，
    # 结果对实际可操作的组合没有代表性。冻结的历史产物不受此开关影响。
    exclude_gem: bool = True
    # 持仓遇到除权、但公告条款与累计复权因子对不上（或缺独立记录）时的处理：
    # "raise" 中止回测（原严格口径，冻结产物按此生成）；
    # "factor" 按因子连续性折算股数继续，并把每一笔记入诊断，供隔离对比使用。
    corporate_mismatch: str = "raise"

    # ---------- 因子 / 标签 ----------
    label_horizon: int = 10             # 预测未来 N 个交易日超额收益
    warmup_days: int = 260              # 因子预热期（最长回看窗口）
    # 行业内相对强弱因子。实测**有害**：同一配置下 7 年里有 5 年变差
    # （年化 9.96%→6.37%）。它们与已有的 ret_20 等高度共线，加入后只是把信号
    # 拆散到相关特征上、放大了打分尾部的方差，而组合只取尾部。默认关闭。
    use_industry_factors: bool = False
    # 外部数据因子（股东户数/业绩预告/龙虎榜）。与量价因子相关性低，
    # 是目前唯一还有信息增量的方向。需先跑 scripts/09_fetch_ext.py 缓存数据。
    use_ext_factors: bool = False

    # ---------- 模型 ----------
    train_days: int = 750               # 滚动训练窗口（交易日）
    retrain_every: int = 20             # 每 N 个交易日重训一次
    lgb_params: dict = field(default_factory=lambda: {
        "objective": "regression",
        "metric": "l2",
        "learning_rate": 0.03,
        "num_leaves": 31,
        "min_data_in_leaf": 200,
        "feature_fraction": 0.8,
        "bagging_fraction": 0.8,
        "bagging_freq": 5,
        "lambda_l2": 1.0,
        "verbose": -1,
        "num_threads": 0,
        "seed": 42,
    })
    num_boost_round: int = 300

    # ---------- 组合 ----------
    # top_n 是「集中度风险旋钮」而不是纯优化参数：实测 8~12 只的风险调整收益最好，
    # 但个股特质风险显著上升（见 output/optimize_experiment.csv 与 README）。
    top_n: int = 15                     # 每期持仓只数
    rebalance_every: int = 20           # 调仓周期（交易日）
    max_weight: float = 0.10            # 单票权重上限
    min_score_pct: float = 0.0          # 入选最低分位要求（0 = 不限制）

    # 权重方案：equal=等权, inv_vol=逆波动率, rank_decay=按名次衰减
    # 实测 inv_vol 在不牺牲收益的前提下降低回撤，故设为默认。
    weighting: str = "inv_vol"
    rank_decay: float = 1.0             # rank_decay 方案下第 k 名权重 ∝ 1/k^rank_decay

    # 行业约束：单一行业最多入选几只（0 = 不限制）
    # 用于压制组合在单一产业链上的集中，是风格暴露的主要来源之一。
    max_per_industry: int = 0

    # ---------- 回撤刹车 ----------
    # 实测无效甚至有害：本策略的 alpha 正是「暴跌后买入」，刹车恰好在最有优势时离场。
    # 保留实现供研究，默认关闭。
    drawdown_brake: float = 0.0         # 0 = 关闭
    drawdown_brake_scale: float = 0.5
    drawdown_recover: float = 0.05

    # ---------- 选股端风险约束（不改动模型打分） ----------
    # 实测：额外的流动性下限与自由落体过滤会把 alpha 的来源一起滤掉
    # （见 scripts/04_tune_selection.py 与 output/selection_experiment.csv），
    # 因此默认关闭，仅在研究时显式打开。
    sel_min_amount_ma20: float = 0.0    # 0 = 不额外限制（基础池已有 3000 万门槛）
    sel_max_vol_pct: float = 1.0        # 1.0 = 不剔除
    sel_min_ret_20: float = -1.0        # -1.0 = 不过滤
    sel_min_ret_5: float = -1.0

    # ---------- 中性化与仓位闸门 ----------
    # 实测有效的是仓位闸门；中性化单独使用收益改善有限且不回撤，
    # 与闸门叠加后反而更差，故默认关闭。
    neutralize_size: bool = False
    neutralize_vol: bool = False
    use_regime_filter: bool = True      # 启用市场状态闸门
    regime_mode: str = "hysteresis"     # hysteresis=带迟滞, plain=纯均线, scaled=连续仓位
    regime_ma: int = 60                 # 闸门均线周期
    regime_buffer: float = 0.0          # plain 模式：需高出均线的比例才入场
    regime_enter: float = 0.0           # hysteresis 模式：高于均线*(1+enter) 进场
    regime_exit: float = -0.02          # hysteresis 模式：跌破均线*(1+exit) 离场
    regime_band: float = 0.04           # scaled 模式：偏离均线 ±band 对应仓位 0→100%

    # ---------- 交易成本 ----------
    commission: float = 0.00025         # 佣金，双边
    min_commission: float = 5.0         # 单笔最低佣金（元）
    stamp_tax: float = 0.0005           # 印花税，卖出单边
    slippage: float = 0.001             # 滑点，双边

    # ---------- 资金 ----------
    init_cash: float = 1_000_000.0

    def to_dict(self) -> dict:
        return asdict(self)

    def save(self, path: Path) -> None:
        Path(path).write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @classmethod
    def load(cls, path: Path) -> "Config":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in raw.items() if k in known})


CONFIG = Config()
