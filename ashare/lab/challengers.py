"""阶段 6 的可选对照模型。只对已成熟训练窗拟合，不参与当日锁单。"""

from contextlib import nullcontext

import numpy as np


REFIT = 20


def available(lines):
    models = {}
    try:
        from sklearn.linear_model import LogisticRegression
    except (ImportError, OSError):
        lines.append("scikit-learn 未安装或无法加载，未运行逻辑回归。")
    else:
        models["逻辑回归"] = LogisticRegression
    try:
        import lightgbm
    except (ImportError, OSError):
        lines.append("LightGBM 未安装或无法加载，未运行该模型。")
    else:
        models["LightGBM"] = lightgbm
    return models


def blas_limit():
    # 四列的小矩阵在线程间调度比计算本身贵；退出本阶段后恢复原设置。
    try:
        from threadpoolctl import threadpool_limits
    except ImportError:
        return nullcontext()
    return threadpool_limits(limits=1, user_api="blas")


def fit(models, batches):
    """与岭回归共享 [1, X, y] 训练行。只返回排序分数，不输出概率。"""
    rows = np.concatenate(batches)
    x, y = rows[:, 1:-1], rows[:, -1]
    predict = {}
    if "逻辑回归" in models:
        positive = y > 0
        if positive.any() and not positive.all():
            mean, sd = x.mean(axis=0), x.std(axis=0)
            inv = np.divide(1, sd, out=np.zeros_like(sd), where=sd > 1e-7)
            logit = models["逻辑回归"](C=1.0, solver="lbfgs", max_iter=100)
            logit.fit((x - mean) * inv, positive)
            predict["逻辑回归"] = lambda batch: logit.decision_function((batch - mean) * inv)
    if "LightGBM" in models:
        lgb = models["LightGBM"]
        params = dict(objective="regression", num_leaves=7, learning_rate=.05, max_bin=63,
                      seed=42, deterministic=True, force_col_wise=True, num_threads=1, verbosity=-1)
        tree = lgb.train(params, lgb.Dataset(x, label=y), num_boost_round=24)
        predict["LightGBM"] = lambda batch: tree.predict(batch, num_threads=1)
    return predict
