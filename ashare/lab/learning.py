"""阶段 6：保留近期岭回归观察，另做多年同日样本外模型对照。"""

import numpy as np

from . import challengers


_FEATURES = ["r1", "r5", "r20", "vx"]
_TRAIN = 120
_MIN_TRAIN = 20
_VALID = 252
_WAIT = 1 + 5 + 3  # 次日开盘进，五日后开盘出，最多顺延三日
_PENALTY = 1.0


def _fit(moment):
    """由训练集 [1, X, y] 的交叉乘积求均值、标准差和岭系数。"""
    mean = moment[0, 1:] / moment[0, 0]
    cov = moment[1:, 1:] / moment[0, 0] - np.outer(mean, mean)
    sd = np.sqrt(np.maximum(cov.diagonal()[:-1], 0))
    inv = np.divide(1, sd, out=np.zeros_like(sd), where=sd > 1e-7)
    corr = cov[:-1, :-1] * np.outer(inv, inv)
    weights = np.linalg.solve(corr + _PENALTY * np.eye(len(sd)), cov[:-1, -1] * inv)
    return mean[:-1], inv, weights


def _walk_forward(panel, days, day, models, *, rankings=None):
    paired, ranking = [], []
    metrics = {"train_days": 0, "train_rows": 0, "candidates": 0}
    # 样本按日期、代码升序生成。只切当天的行，避免复制多年面板。
    starts = panel["date"].searchsorted(days)
    stops = panel["date"].searchsorted(days, side="right")
    moments, batches = {}, {}
    common, predict = [], {}
    refit_at = 0
    coverage = dict(days=0, slots=0, rows=0, complete=0, known=0, unfit=0,
                    resolved={name: 0 for name in ("涨幅榜", "岭回归", *models)})
    slots = model_count = base_count = 0
    universe = []
    last_valid = len(days) - 1 - _WAIT
    for i, date in enumerate(days):
        cutoff = i - _WAIT
        expired = cutoff - _TRAIN - 1
        moments.pop(expired, None)
        batches.pop(expired, None)
        if date != day and (i > last_valid or starts[i] == stops[i]):
            continue
        batch = panel.iloc[starts[i]:stops[i]]
        x = batch[_FEATURES].to_numpy(dtype=float)
        complete = np.isfinite(x).all(axis=1)
        x = x[complete]
        if date == day:
            metrics["candidates"] = len(x)
        else:
            # 整批等最迟出口，避免近期只有未顺延的票先进入样本。
            y = batch["y5"].to_numpy(dtype=float)[complete]
            end = batch["end5"].to_numpy(dtype=object, na_value="")[complete]
            known = np.isfinite(y) & (end > date) & (end <= days[i + _WAIT])
            if known.any():
                rows = np.column_stack((np.ones(known.sum()), x[known], y[known]))
                moments[i] = rows.T @ rows
                if models:
                    batches[i] = rows

        # 截止日不含当天到期的批次；两类模型共用同一个训练窗口。
        train = [j for j in range(max(0, cutoff - _TRAIN), cutoff) if j in moments]
        if date == day:
            metrics["train_days"] = len(train)
            metrics["train_rows"] = int(sum(moments[j][0, 0] for j in train))
        if len(train) < _MIN_TRAIN or not len(x):
            continue
        mean, inv, weights = _fit(sum(moments[j] for j in train))
        scores = ((x - mean) * inv) @ weights
        order = np.argsort(-scores, kind="stable")
        if rankings is not None:
            codes = batch['code'].to_numpy()[complete]
            rankings[date] = [(str(codes[k]), round(float(scores[k]), 6)) for k in order[:10]]
        if date == day:
            metrics["weights"] = dict(zip(_FEATURES, weights.tolist()))
            codes = batch["code"].to_numpy()[complete]
            ranking.extend({"code": str(codes[k]), "score": round(float(scores[k]), 6)}
                           for k in order[:10])
            continue
        if len(x) < 2:
            continue
        k = min(10, max(1, len(x) // 5))
        base = np.argsort(-x[:, _FEATURES.index("r5")], kind="stable")[:k]
        if models and i >= refit_at:
            predict = challengers.fit(models, [batches[j] for j in train])
            refit_at = i + challengers.REFIT
        selected = {"涨幅榜": base, "岭回归": order[:k]}
        for name, score in predict.items():
            selected[name] = np.argsort(-score(x), kind="stable")[:k]

        # 排名锁定后才看可核算性；各组均不拿后排补缺。
        resolved = {name: pos[known[pos]] for name, pos in selected.items()}
        if len(predict) != len(models):
            coverage["unfit"] += 1
        else:
            coverage["days"] += 1
            coverage["slots"] += k
            coverage["rows"] += len(batch)
            coverage["complete"] += len(x)
            coverage["known"] += int(known.sum())
            for name, pos in resolved.items():
                coverage["resolved"][name] += len(pos)
            if all(len(pos) for pos in resolved.values()):
                means = {name: float(y[pos].mean()) for name, pos in resolved.items()}
                common.append({"date": str(date), "全样本": float(y[known].mean()), **means})

        # 阶段 8 仍只接收最近 252 日的岭回归与涨幅榜配对，不受可选模型缺数影响。
        if i <= last_valid - _VALID:
            continue
        model, base = resolved["岭回归"], resolved["涨幅榜"]
        slots += k
        model_count += len(model)
        base_count += len(base)
        if len(model) and len(base):
            universe.append(float(y[known].mean()))
            paired.append({"date": str(date), "end": str(max(end[model].max(), end[base].max())),
                           "model": float(y[model].mean()), "base": float(y[base].mean())})

    metrics.update(paired_days=len(paired), slots=slots, model_known=model_count, base_known=base_count)
    if universe:
        metrics['universe_pct'] = sum(universe) / len(universe)
    return paired, ranking, metrics, common, coverage


def _comparison(common, coverage, models, lines):
    lines.append("全历史样本外对照：岭回归逐日重训。可选模型使用相同四项特征、训练窗和隔离期，"
                 f"每 {challengers.REFIT} 个交易日重训一次，期间只更新当日特征。参数固定，不按验证结果选优。")
    if "逻辑回归" in models:
        lines.append("逻辑回归按扣费后五日净收益是否为正学习排序（训练窗标准化，L2，C=1）。"
                     f"训练窗只有一类时不打分，跳过 {coverage['unfit']} 个信号日。")
    if "LightGBM" in models:
        lines.append("LightGBM 拟合五日净收益（24 轮，每树最多 7 叶，学习率 0.05）。")
    resolved = '、'.join(f"{name} {n:,}" for name, n in coverage['resolved'].items())
    lines.append(f"各组都能排序的 {coverage['days']} 日共 {coverage['rows']:,} 条，特征完整 "
                 f"{coverage['complete']:,} 条，其中结果可核 {coverage['known']:,} 条。"
                 f"各榜各 {coverage['slots']:,} 个位置，可核：{resolved}。"
                 f"缺结果不补位，任一组全缺则同日剔除，剩 {len(common)} 个共同日。")
    if not common:
        lines.append("无共同验证日，无法比较模型。")
        return []

    names = ["岭回归", *models]
    yearly = {}
    for row in common:
        yearly.setdefault(row["date"][:4], []).append(row)
    lines.append(f"{common[0]['date']} 至 {common[-1]['date']}，按信号年看稳定性。"
                 "同日各组内等权、再按日等权；全样本仅含特征完整且有结果的股票。"
                 "首尾年份可能不完整，持有期重叠，年度均值不是年化收益。")
    lines.extend(["|信号年|共同日|涨幅榜|全样本|" + "|".join(names) + "|",
                  "|---|" + "---:|" * (3 + len(names))])
    comparison = []
    for year, rows in [("全部", common), *yearly.items()]:
        averages = {name: sum(r[name] for r in rows) / len(rows) for name in ("涨幅榜", "全样本", *names)}
        lines.append(f"|{year}|{len(rows)}|" + "|".join(f"{v:+.2f}%" for v in averages.values()) + "|")
        if year == "全部":
            base, universe = averages["涨幅榜"], averages["全样本"]
            for name in names:
                value = averages[name]
                comparison.append(dict(name=name, days=len(rows), model_pct=value, base_pct=base,
                                       universe_pct=universe, vs_universe_pp=value - universe))
    for item in comparison:
        lines.append(f"{item['name']} 较涨幅榜 {item['model_pct'] - item['base_pct']:+.2f} 个百分点，"
                     f"较全样本 {item['vs_universe_pp']:+.2f} 个百分点。")
    return comparison


def run(ctx: dict) -> dict:
    day, panel = ctx["day"], ctx["panel"]
    days = [d for d in ctx["calendar"] if d <= day]
    metrics = {"horizon": 5, "paired_days": 0, "model_pct": None, "base_pct": None,
               "excess_pp": None, "beat_pct": None}
    lines = [
        "固定岭回归（平均平方误差加系数平方和），用 1、5、20 日涨幅和量比拟合五日净收益。"
        f"只用训练集标准化，缺特征不排；滚动 {_TRAIN} 个信号日，至少 {_MIN_TRAIN} 日有样本。",
        f"次日开盘至五日后开盘，沿用已扣成本的净收益。训练和检验均留足 {_WAIT} 个交易日等顺延，"
        "训练结果日严格早于打分日。两组各取前 20%（向下取整，最少 1 只、最多 10 只），同分按代码。",
    ]
    result = {"title": "五日机器学习对照", "summary": "训练或验证样本不足，优势不可证实。",
              "lines": lines, "metrics": metrics, "ranking": [], "paired": [], "comparison": []}
    if panel.empty or not days:
        lines.append("缺少可用交易日或主板样本。")
        return result

    notes = []
    models = challengers.available(notes)
    with challengers.blas_limit():
        paired, ranking, counts, common, coverage = _walk_forward(panel, days, day, models)
    result.update(paired=paired, ranking=ranking)
    metrics.update(counts)
    slots, model_count, base_count = counts["slots"], counts["model_known"], counts["base_known"]
    lines.append(f"最近最多 {_VALID} 个已过顺延期的信号日，基准按近五日涨幅从高到低。"
                 f"两组各 {slots} 个位置，模型可核算 {model_count} 个、基准 {base_count} 个。"
                 "缺结果不补位、不计零，可能有成交偏差；两边都有结果才纳入，先组内等权再按日等权。")
    if paired:
        model_avg = sum(p["model"] for p in paired) / len(paired)
        base_avg = sum(p["base"] for p in paired) / len(paired)
        beat = 100 * sum(p["model"] > p["base"] for p in paired) / len(paired)
        metrics.update(model_pct=model_avg, base_pct=base_avg, excess_pp=model_avg - base_avg, beat_pct=beat)
        market = metrics['universe_pct']
        metrics['vs_universe_pp'] = model_avg - market
        caveat = "样本短，优势不可证实" if len(paired) < 120 else "仅作探索，优势未经独立确认"
        result["summary"] = (f"近期样本外 {len(paired)} 个配对日，五日均净收益岭回归 {model_avg:+.2f}%、"
                              f"五日涨幅榜 {base_avg:+.2f}%、同日可比全样本 {market:+.2f}%；{caveat}。")
        lines.append(f'模型较涨幅榜 {model_avg - base_avg:+.2f} 个百分点，较同日特征完整且有结果的全样本 '
                     f'{model_avg - market:+.2f} 个百分点。两个参照均按相同配对日等权。')
        lines.append(f"{paired[0]['date']} 至 {paired[-1]['date']}，模型严格高于基准的天数占 {beat:.1f}%。"
                     "持有期重叠，配对日并非独立样本，均值不是账户累计收益。")
    if ranking:
        lines.append(f"{day} 研究排序（{metrics['train_days']} 天、{metrics['train_rows']} 条训练样本，"
                     f"{metrics['candidates']} 只可排；分数为去截距模型值，仅供比较）："
                     + "、".join(f"{r['code']}（{r['score']:+.3f}）" for r in ranking))
    else:
        lines.append(f"{day} 无研究排名：训练样本覆盖 {metrics['train_days']} 日，"
                     f"当日特征齐全 {metrics['candidates']} 只。")
    lines.extend(notes)
    result["comparison"] = _comparison(common, coverage, models, lines)
    if result['comparison']:
        summary = '、'.join(f"{r['name']} {r['model_pct']:+.2f}%" for r in result['comparison'])
        ref = result['comparison'][0]
        result['summary'] += (f"全历史 {ref['days']} 个共同验证日：{summary}，"
                              f"全样本 {ref['universe_pct']:+.2f}%，涨幅榜 {ref['base_pct']:+.2f}%。")
    return result
