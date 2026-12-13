r"""QMT xtdata 分钟线最小探针：确认能不能读到 1 分钟 K 线、能不能收到实时推送。

只在本机手动运行，不进 run.cmd、不进计划任务、不碰复盘流程。
只依赖标准库 + xtquant（装了才有）；没装时只做自检并给出明确结论。

用法（PowerShell 5.1）：
    $py = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
    & $py scripts\qmt_minute_probe.py --check-only
    & $py scripts\qmt_minute_probe.py                       # 历史 3 天 + 订阅 20 秒
    & $py scripts\qmt_minute_probe.py --codes 600000.SH,000001.SZ --days 5 --listen 30
    & $py scripts\qmt_minute_probe.py --mode history         # 只读历史分钟线
    & $py scripts\qmt_minute_probe.py --mode subscribe --period tick   # 先验证推送通不通

xtquant 有两处来源，版本要和本机客户端对得上：
    1) QMT 客户端安装目录里自带一份（通常在 bin.x64\\Lib\\site-packages\\xtquant），
       用 --xtquant-path 指到那个 site-packages 目录最稳，不会版本错配；
    2) pip 安装的同名包。

退出码：
    0  成功（历史有数；订阅模式另要求收到推送）
    2  找不到 xtquant
    3  历史分钟线为空
    4  交易时段内订阅没收到推送（非交易时段空推送不算失败）
    5  其它异常

输出：data/qmt_probe/<yyyymmdd-HHMMSS>/summary.json、bars.jsonl、push.jsonl。
控制台只打结论和最后几根 K 线，原始明细都在文件里。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "data" / "qmt_probe"


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def scalar(value):
    """订阅回调和 DataFrame 里的值可能是 numpy 标量、list 或 Series，统一取成一个值。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "item") and callable(value.item):
        try:
            return value.item()
        except Exception:
            pass
    if isinstance(value, (list, tuple)) or hasattr(value, "__len__"):
        try:
            return scalar(value[-1]) if len(value) else None
        except Exception:
            pass
    return str(value)


def frame_rows(obj) -> list[dict]:
    """把 get_market_data_ex 的返回（DataFrame 或 dict of columns）转成行列表。"""
    rows: list[dict] = []
    if obj is None:
        return rows
    if hasattr(obj, "index") and hasattr(obj, "columns") and hasattr(obj, "to_dict"):
        try:
            records = obj.to_dict("records")
        except Exception:
            records = []
        for idx, record in zip(obj.index, records):
            row = {"time": str(idx)}
            row.update({str(k): scalar(v) for k, v in record.items()})
            rows.append(row)
        return rows
    if isinstance(obj, dict):
        keys = list(obj.keys())
        length = 0
        for value in obj.values():
            try:
                length = max(length, len(value))
            except TypeError:
                length = max(length, 1)
        for i in range(length):
            row = {}
            for key in keys:
                value = obj[key]
                try:
                    row[str(key)] = scalar(value[i])
                except Exception:
                    row[str(key)] = scalar(value)
            rows.append(row)
        return rows
    if isinstance(obj, list):
        for item in obj:
            rows.append(item if isinstance(item, dict) else {"value": scalar(item)})
    return rows


def qmt_processes() -> list[str]:
    """看本机有没有 QMT/miniQMT 客户端在跑，只用来给结论补一句。"""
    import subprocess

    try:
        done = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"], capture_output=True, timeout=15
        )
        text = done.stdout.decode("gbk", errors="replace")
    except Exception:
        return []
    names = []
    for line in text.splitlines():
        name = line.split('","')[0].strip('"').strip()
        if name and name.lower().startswith(("xtminiqmt", "xtitclient", "xtitrader")):
            names.append(name)
    return names


def market_open_hint() -> bool:
    """粗判是否在 A 股连续竞价时段，只用于解释“订阅没推送”，不参与判定。"""
    now = datetime.now()
    if now.weekday() >= 5:
        return False
    hm = now.hour * 60 + now.minute
    return (9 * 60 + 30 <= hm <= 11 * 60 + 30) or (13 * 60 <= hm <= 15 * 60)


def import_xtdata(extra_path: str):
    if extra_path:
        path = Path(extra_path).expanduser()
        if not path.is_dir():
            raise FileNotFoundError(f"--xtquant-path 不是目录：{path}")
        sys.path.insert(0, str(path))
    import xtquant  # noqa: F401
    from xtquant import xtdata

    return xtquant, xtdata


def write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_history(xtdata, code: str, start: str, end: str) -> tuple[list[dict], str]:
    """下载并读一段 1 分钟线；返回 (行, 错误说明)。"""
    try:
        xtdata.download_history_data(code, period="1m", start_time=start, end_time=end)
    except Exception as exc:  # 下载失败不影响后面直接读本地缓存
        dl_error = f"{type(exc).__name__}: {exc}"
    else:
        dl_error = ""
    try:
        data = xtdata.get_market_data_ex(
            [],
            [code],
            period="1m",
            start_time=start,
            end_time=end,
            count=-1,
            dividend_type="none",
            fill_data=True,
        )
    except Exception as exc:
        return [], f"get_market_data_ex 失败 {type(exc).__name__}: {exc}"
    if not isinstance(data, dict):
        return [], f"返回类型异常：{type(data).__name__}"
    rows = frame_rows(data.get(code))
    if not rows and dl_error:
        return [], f"没有数，且下载报错 {dl_error}"
    return rows, dl_error


def run(args) -> int:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = Path(args.out).expanduser() / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    procs = qmt_processes()
    summary = {
        "at": now_text(),
        "python": sys.executable,
        "python_version": sys.version.split()[0],
        "codes": codes,
        "mode": args.mode,
        "qmt_processes": procs,
        "market_open_hint": market_open_hint(),
        "xtquant": None,
        "history": {},
        "subscribe": None,
        "verdict": "",
    }

    print("== QMT xtdata 分钟线探针 ==")
    print(f"时间   {summary['at']}")
    print(f"解释器 {sys.executable}（Python {summary['python_version']}）")
    print(f"客户端进程 {'、'.join(procs) if procs else '未发现（XtMiniQmt / XtItClient）'}")

    try:
        xtquant, xtdata = import_xtdata(args.xtquant_path)
    except ModuleNotFoundError as exc:
        print(f"xtquant 未找到：{exc.name}")
        print("结论：本机没有可用的 xtquant，先装 QMT/miniQMT 客户端，")
        print("      再用 --xtquant-path 指向客户端里的 site-packages 目录，或 pip 装对应版本。")
        summary["verdict"] = "xtquant 未安装"
        (out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return 2
    except Exception as exc:
        print(f"加载 xtquant 失败：{type(exc).__name__}: {exc}")
        summary["verdict"] = f"加载失败 {type(exc).__name__}"
        (out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return 5

    version = getattr(xtquant, "__version__", "") or getattr(xtdata, "__version__", "")
    summary["xtquant"] = {
        "version": str(version) if version else "未知",
        "module": str(Path(xtquant.__file__).resolve()) if getattr(xtquant, "__file__", None) else "",
    }
    print(f"xtquant {summary['xtquant']['version']}  {summary['xtquant']['module']}")

    if args.check_only:
        summary["verdict"] = "自检通过（未取数，按 --check-only）"
        print("结论：自检通过；去掉 --check-only 才会真的取数。")
        (out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return 0

    try:
        connect = getattr(xtdata, "connect", None)
        if callable(connect):
            connect()
    except Exception as exc:
        print(f"connect() 提示：{type(exc).__name__}: {exc}（继续尝试取数）")

    if args.mode in ("history", "both"):
        start = (datetime.now() - timedelta(days=args.days + 3)).strftime("%Y%m%d")
        end = datetime.now().strftime("%Y%m%d")
        all_rows: list[dict] = []
        for code in codes:
            rows, error = read_history(xtdata, code, start, end)
            if error:
                print(f"[{code}] 提示：{error}")
            if rows:
                print(
                    f"[{code}] 1 分钟线 {len(rows)} 根，"
                    f"{rows[0].get('time')} → {rows[-1].get('time')}"
                )
                for row in rows[-3:]:
                    print(
                        "        {time}  O {open} H {high} L {low} C {close} V {volume}".format(
                            **{k: row.get(k, "-") for k in
                               ("time", "open", "high", "low", "close", "volume")}
                        )
                    )
            else:
                print(f"[{code}] 1 分钟线 0 根")
            for row in rows:
                all_rows.append({"code": code, **row})
            summary["history"][code] = {
                "rows": len(rows),
                "first": rows[0].get("time") if rows else None,
                "last": rows[-1].get("time") if rows else None,
                "error": error or None,
            }
        write_jsonl(out_dir / "bars.jsonl", all_rows)
        if not all_rows:
            summary["verdict"] = "历史分钟线为空"
            print("结论：没读到分钟线（客户端是否登录、是否有该股行情权限？）")
            (out_dir / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return 3

    if args.mode in ("subscribe", "both"):
        events: list[dict] = []

        def on_data(datas):
            for code, fields in (datas or {}).items():
                record = {"code": code, "recv": now_text()}
                if isinstance(fields, dict):
                    record["fields"] = {str(k): scalar(v) for k, v in fields.items()}
                else:
                    record["fields"] = {"raw": str(fields)[:400]}
                events.append(record)

        seqs = []
        for code in codes:
            try:
                seqs.append(
                    (
                        code,
                        xtdata.subscribe_quote(
                            code, period=args.period, count=-1, callback=on_data
                        ),
                    )
                )
                print(f"[{code}] 已订阅 {args.period} 线")
            except Exception as exc:
                print(f"[{code}] 订阅失败 {type(exc).__name__}: {exc}")

        if not seqs:
            summary["subscribe"] = {"events": 0, "error": "全部订阅失败"}
            summary["verdict"] = "订阅失败"
            print("结论：订阅接口调用失败。")
            (out_dir / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return 5

        deadline = time.time() + max(1.0, args.listen)
        try:
            while time.time() < deadline:
                time.sleep(0.2)
        finally:
            for code, seq in seqs:
                try:
                    xtdata.unsubscribe_quote(seq)
                except Exception:
                    pass

        write_jsonl(out_dir / "push.jsonl", events)
        summary["subscribe"] = {
            "seconds": args.listen,
            "events": len(events),
            "last": events[-1] if events else None,
        }
        print(f"订阅 {args.listen:g} 秒收到 {len(events)} 条推送")
        if not events:
            if not market_open_hint():
                print("结论：没收到推送，但现在是交易时段外，属正常；")
                print("      历史分钟线能读到就算接口通了，盘中再跑一次看推送。")
                summary["verdict"] = (
                    "历史可用，订阅未验证（非交易时段）"
                    if args.mode == "both"
                    else "订阅未验证（非交易时段）"
                )
            else:
                print("结论：交易时段内也没收到推送。1 分钟周期只在每根 K 线结束后推一次，")
                print("      监听窗口要覆盖整分钟（--listen 90），或先 --period tick 验证推送通不通。")
                summary["verdict"] = "订阅无推送（交易时段内）"
                (out_dir / "summary.json").write_text(
                    json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                return 4

    if not summary["verdict"]:
        summary["verdict"] = "成功"
        print("结论：接口可用。")
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"明细已写入 {out_dir}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="QMT xtdata 分钟线最小探针")
    parser.add_argument("--codes", default="600000.SH,000001.SZ", help="逗号分隔，形如 600000.SH")
    parser.add_argument("--days", type=int, default=3, help="往回多取几天（自然日）")
    parser.add_argument("--listen", type=float, default=20.0, help="订阅监听秒数")
    parser.add_argument("--mode", choices=("history", "subscribe", "both"), default="both")
    parser.add_argument(
        "--period", default="1m", help="订阅周期：1m 或 tick（1m 每根结束后才推一次）"
    )
    parser.add_argument("--xtquant-path", default="", help="xtquant 所在 site-packages 目录")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--check-only", action="store_true", help="只做自检，不取数")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except KeyboardInterrupt:
        print("已中断。")
        return 5
    except Exception as exc:
        print(f"运行失败 {type(exc).__name__}: {exc}")
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
