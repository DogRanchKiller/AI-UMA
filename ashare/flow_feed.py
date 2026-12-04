"""只读的沪深 A 股收盘主力净额。东财全行情和数据宝行业报道是两套口径，绝不补拼。

fetch_snapshot 先取有逐股日期/时间戳的最新行情；失败才在公开新闻栏目找目标日收盘报道。
fetch_articles 接受手选的同日东方财富转载原文，可回查历史。两者都不写缓存、不需 token。
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as PoolTimeout
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from itertools import islice

import requests
from lxml import etree, html  # 已锁定的 akshare 依赖 lxml，无需引入新安装项

_SH = timezone(timedelta(hours=8))
_MARKET = "https://push2.eastmoney.com/api/qt/clist/get"
_RANK = "https://data.eastmoney.com/zjlx/detail.html"
_MAPPING = "https://data.eastmoney.com/newstatic/js/zjlx/detail.js"
_NEWS = "https://np-listapi.eastmoney.com/comm/web/getNewsByColumns"
_ARTICLES = "https://finance.eastmoney.com/a/"
_ARTICLE = re.compile(re.escape(_ARTICLES) + r"([0-9]{18})\.html")
# 原站资金流页面的「沪深A股」市场过滤器；非投资范围过滤器，创业板同样保留供下游排除。
_FS = "m:0+t:6+f:!2,m:0+t:13+f:!2,m:0+t:80+f:!2,m:1+t:2+f:!2,m:1+t:23+f:!2"
_FIELDS = "f2,f3,f5,f12,f13,f14,f62,f100,f124,f297"
_PAGE_SIZE, _MIN_TOTAL, _MAX_PAGES = 100, 4000, 90
_MAX_ARTICLES, _NEWS_PAGES = 31, 64
_SECTORS = frozenset("农林牧渔 基础化工 钢铁 有色金属 电子 家用电器 食品饮料 纺织服饰 轻工制造 医药生物 公用事业 交通运输 房地产 商贸零售 社会服务 综合 建筑材料 建筑装饰 电力设备 国防军工 计算机 传媒 通信 银行 非银金融 汽车 机械设备 煤炭 石油石化 环保 美容护理".split())
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?")
_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"}


class FlowFeedError(RuntimeError):
    """无可核验的指定日收盘口径；不等同于零净流入。"""


def _day(as_of: str) -> date:
    try:
        day = date.fromisoformat(as_of)
    except (TypeError, ValueError) as exc:
        raise FlowFeedError("as_of 必须为 YYYY-MM-DD") from exc
    if day.isoformat() != as_of:
        raise FlowFeedError("as_of 必须为 YYYY-MM-DD")
    return day


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise FlowFeedError("数据源超过总时限")
    return left


def _read(url, params, deadline):
    left = _remaining(deadline)
    try:
        with requests.get(url, params=params, headers=_HEADERS, stream=True,
                          timeout=(min(2.5, left), min(3.5, left)), allow_redirects=False) as response:
            if response.status_code != 200:
                raise FlowFeedError(f"{url} HTTP {response.status_code}")
            body = bytearray()
            for chunk in response.iter_content(32_768):
                _remaining(deadline)
                body.extend(chunk)
                if len(body) > 2_000_000:
                    raise FlowFeedError(f"{url} 响应超限")
            return bytes(body)
    except requests.RequestException as exc:
        # 不回显可能包含代理地址/凭证的异常详情。
        raise FlowFeedError(f"{url} 网络错误 {type(exc).__name__}") from exc


def _json(url, params, deadline):
    try:
        result = json.loads(_read(url, params, deadline))
    except (ValueError, UnicodeError) as exc:
        raise FlowFeedError(f"{url} 不是有效 JSON") from exc
    if not isinstance(result, dict):
        raise FlowFeedError(f"{url} JSON 类型异常")
    return result


def _parallel(fn, values, deadline):
    # 没有重试、无界分页或代理设置；失败立即取消排队的工作，已发请求有短超时。
    pool = ThreadPoolExecutor(max_workers=4)
    try:
        return list(pool.map(fn, values, timeout=_remaining(deadline)))
    except PoolTimeout as exc:
        raise FlowFeedError("批量取数超过总时限") from exc
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _num(value, field):
    raw = str(value).strip()
    if len(raw) > 30 or not _DECIMAL.fullmatch(raw):
        raise FlowFeedError(f"{field} 非有效数值：{raw[:30]}")
    return Decimal(raw.replace(",", ""))


def _yuan(value, multiplier=1):
    amount = _num(value, "主力资金净额") * multiplier
    return int(amount) if amount == amount.to_integral_value() else float(amount)


def _missing(value):
    return value is None or isinstance(value, str) and value.strip() in ("", "-", "--")


def _text(value, field):
    if not isinstance(value, str) or _missing(value):
        raise FlowFeedError(f"缺少{field}")
    return value.strip()


def _exchange(code):
    if isinstance(code, str) and re.fullmatch(r"[0-9]{6}", code):
        if code.startswith(("600", "601", "603", "605", "688", "689")):
            return "SH"
        if code.startswith(("000", "001", "002", "003", "300", "301", "302")):
            return "SZ"
    raise FlowFeedError(f"不是可识别的沪深 A 股表内代码：{code!r}")


# 本机时钟可能比交易所慢几秒（实测 Windows 时间服务未同步时慢约 3 秒），
# 收盘后行情的 f124 仍在刷新，若严格要求 stamp <= 本机时间会把当天真实收盘误判成“未来”。
_CLOCK_SKEW = timedelta(seconds=120)


def _check_close(stamp, day):
    if stamp.date() != day or stamp.hour < 15 or stamp > datetime.now(_SH) + _CLOCK_SKEW:
        raise FlowFeedError(f"非目标日已发生的收盘时间：{stamp.isoformat()}，目标 {day}")


def _evidence(day):
    return {"trade_date": day.isoformat(), "close_verified": True, "timezone": "Asia/Shanghai"}


def _market_page(pn, deadline):
    params = {"pn": pn, "pz": _PAGE_SIZE, "po": 0, "np": 1, "fltt": 2, "invt": 2,
              "fid": "f12", "fs": _FS, "fields": _FIELDS}
    result = _json(_MARKET, params, deadline)
    data = result.get("data")
    if result.get("rc") != 0 or not isinstance(data, dict) or not isinstance(data.get("diff"), list):
        raise FlowFeedError(f"东财第 {pn} 页 API 出错/结构变化")
    total = data.get("total")
    if type(total) is not int or not _MIN_TOTAL <= total <= _PAGE_SIZE * _MAX_PAGES:
        raise FlowFeedError(f"东财第 {pn} 页沪深清单总数不可信：{total!r}")
    if len(data["diff"]) != min(_PAGE_SIZE, total - (pn - 1) * _PAGE_SIZE):
        raise FlowFeedError(f"东财第 {pn} 页长度与 total 不符")
    return total, data["diff"]


def _market_snapshot(day, deadline):
    # 稳定按代码排序，验证每页长度、总数、跨页顺序和唯一性。不能把第 1 页当全市场。
    total, first = _market_page(1, deadline)
    rows, codes, skipped = [], [], Counter()
    exchanges = set()

    def ingest(items):
        for item in items:
            if not isinstance(item, dict) or not set(_FIELDS.split(",")).issubset(item):
                raise FlowFeedError("东财行情行缺少所请求的字段")
            code = item["f12"]
            exchange = _exchange(code)
            if str(item["f13"]) != ("1" if exchange == "SH" else "0"):
                raise FlowFeedError(f"东财代码/交易所不一致：{code}")
            if codes and code <= codes[-1]:
                raise FlowFeedError(f"东财分页重复或顺序变化：{code}")
            codes.append(code)
            exchanges.add(exchange)
            if all(_missing(item[f]) for f in ("f2", "f3", "f62")):
                skipped["无价格/涨跌/资金报价（不据此认定停牌）"] += 1
                continue
            if str(item["f297"]) != day.strftime("%Y%m%d"):
                raise FlowFeedError(f"东财 {code} 行交易日 {item['f297']} 不等于 {day}")
            try:
                stamp = datetime.fromtimestamp(int(str(item["f124"])), _SH)
            except (OverflowError, OSError, ValueError) as exc:
                raise FlowFeedError(f"东财 {code} 缺真实报价时间戳") from exc
            _check_close(stamp, day)
            if any(_missing(item[f]) for f in ("f2", "f3", "f5", "f14", "f62", "f100")):
                skipped["部分报价/资金/行业字段为空"] += 1
                continue
            if _num(item["f2"], "收盘价") <= 0 or _num(item["f5"], "成交量") <= 0:
                skipped["没有正的当日成交量或价格"] += 1
                continue
            sector = _text(item["f100"], "东财行业")
            if "概念" in sector:
                raise FlowFeedError(f"东财 {code} 的行业字段为概念")
            rows.append({"code": code, "name": _text(item["f14"], "简称"), "exchange": exchange,
                         "sector": sector, "net_yuan": _yuan(item["f62"]),
                         "pct_change": float(_num(item["f3"], "涨跌幅")), "trade_date": day.isoformat(),
                         "quote_time": stamp.isoformat(), "source_url": f"https://data.eastmoney.com/zjlx/{code}.html"})

    ingest(first)  # 首批已过期时不再访问余下几十页。
    pages = (total + _PAGE_SIZE - 1) // _PAGE_SIZE
    for count, items in _parallel(lambda p: _market_page(p, deadline), range(2, pages + 1), deadline):
        if count != total:
            raise FlowFeedError("东财读取期间 total 改变")
        ingest(items)
    if not rows or len(codes) != total or exchanges != {"SZ", "SH"}:
        raise FlowFeedError("未取得沪深两市有效且分页完整的清单")
    note = f"东财沪深 A 股清单 {pages} 页共 {total} 只；{len(rows)} 只具备目标日收盘成交与资金字段。"
    if skipped:
        note += "未作为零纳入：" + "，".join(f"{k} {v} 只" for k, v in skipped.items()) + "。"
    proof = dict(_evidence(day), api_url=_MARKET, field_reference=_MAPPING, scope_filter=_FS,
                 date_fields="f297=交易日；f124=报价时间(Unix秒)", units="f62=主力净流入元；fltt=2 的 f3=百分点",
                 industry_field="f100=东方财富所属行业（非概念）", pages=pages, reported_total=total, excluded=dict(skipped))
    return {"as_of": day.isoformat(), "source": "东方财富·沪深A股个股资金流", "source_url": _RANK,
            "coverage": "partial" if skipped else "full", "coverage_note": note, "rows": rows, "evidence": proof}


def _norm(el):
    return "".join(unicodedata.normalize("NFKC", el.text_content()).split())


def _article_url(url, day):
    match = _ARTICLE.fullmatch(url) if isinstance(url, str) else None
    if not match or not match[1].startswith(day.strftime("%Y%m%d")):
        raise FlowFeedError(f"须提供目标日 {day} 的东方财富财经 HTTPS 原文 URL")
    return url


def _metadata(doc, url, day):
    # 页面通用推荐区也有大量日期和来源，绝不扫描整页或据 URL/系统日期决定交易日。
    top = doc.xpath('//*[@id="topbox"]')
    body = doc.xpath('//*[@id="ContentBody"]')
    if len(top) != 1 or len(body) != 1:
        raise FlowFeedError("缺少唯一文章标题区或正文")
    mobile = doc.xpath('//head/meta[@name="mobile-agent"]/@content')
    if len(mobile) != 1 or not mobile[0].endswith("url=" + url.replace("//finance.", "//wap.")):
        raise FlowFeedError("页面原文标识与请求 URL 不符")
    titles = top[0].xpath('./div[@class="title"]')
    infos = top[0].xpath('.//*[contains(concat(" ",normalize-space(@class)," ")," infos ")]/*[contains(concat(" ",normalize-space(@class)," ")," item ")]')
    meta = [_norm(i) for i in infos]
    if len(titles) != 1 or not _norm(titles[0]) or [s for s in meta if s.startswith("来源:")] != ["来源:证券时报网"]:
        raise FlowFeedError("标题区未证实来源为证券时报网")
    times = [m for text in meta if (m := re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})日(\d{2}):(\d{2})", text))]
    if len(times) != 1:
        raise FlowFeedError("缺少唯一原文发布时间")
    try:
        stamp = datetime(*map(int, times[0].groups()), tzinfo=_SH)
    except ValueError as exc:
        raise FlowFeedError("原文发布时间无效") from exc
    _check_close(stamp, day)
    return body[0], _norm(titles[0]), stamp


def _article_context(body, day):
    ps = [_norm(p) for p in body.xpath('./p')]
    if not ps or not any("(数据宝)" in p for p in ps) or "(文章来源:证券时报网)" not in ps:
        raise FlowFeedError("正文未证实证券时报数据宝署名")
    # 带月/日的实际行情叙述 + 申万行业口径 + 两市全天收盘；文章时间单独核验。
    lead = re.match(r"沪指(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日(?:上涨|下跌|收平|持平)", ps[0])
    if (not lead or (lead[1] and int(lead[1]) != day.year) or (int(lead[2]), int(lead[3])) != (day.month, day.day)
            or "申万所属行业" not in ps[0] or not any(re.search(r"两市主力资金全天净流[入出]", p) for p in ps)):
        raise FlowFeedError("正文交易日或沪深申万行业全天口径不符")
    pattern = (r"([\u4e00-\u9fff]+)行业今日(?:上涨|下跌|持平|收平)[^,。;]{0,18},全天主力资金净流(入|出)"
               r"([0-9]+(?:\.[0-9]+)?)(亿元|万元),该行业所属的个股共([0-9]+)只")
    details = [m for p in ps if (m := re.match(pattern, p))]
    if len(details) != 1 or details[0][1] not in _SECTORS:
        raise FlowFeedError("缺少唯一申万一级行业/净流出入/单位/所属个股数（概念不当行业）")
    sector, direction, number, unit, members = details[0].groups()
    total = _yuan(number, 100_000_000 if unit == "亿元" else 10_000)
    return sector, total if direction == "入" else -total, int(members)


def _table_rows(table, sector, kind, url, day):
    trs = table.xpath('./tr|./thead/tr|./tbody/tr')
    if len(trs) < 2:
        raise FlowFeedError(f"{sector} 空榜")
    headers = [_norm(c) for c in trs[0].xpath('./th|./td')]
    required = ("代码", "简称", "今日涨跌幅(%)", "主力资金流量(万元)", "今日换手率(%)")
    if len(headers) != len(set(headers)) or not set(required).issubset(headers):
        raise FlowFeedError(f"{sector} 表头缺少今日涨跌幅/万元主力净流量/今日换手率百分比：{headers}")
    indexes = [headers.index(k) for k in required]
    for tr in trs[1:]:
        cells = tr.xpath('./td')
        if len(cells) != len(headers):
            raise FlowFeedError(f"{sector} 表格残缺")
        code, name, pct, amount, turnover = (_norm(cells[i]) for i in indexes)
        exchange = _exchange(code)  # 发行人名称的 H 股弹窗不是该表列出的股票代码。
        net = _yuan(amount, 10_000)
        if (kind == "流入榜" and net < 0) or (kind == "流出榜" and net > 0):
            raise FlowFeedError(f"{sector} {kind} 的表内净额符号相反：{code}")
        row = {"code": code, "name": _text(name, "简称"), "sector": sector, "exchange": exchange,
               "net_yuan": net, "pct_change": float(_num(pct, "今日涨跌幅")),
               "trade_date": day.isoformat(), "source_url": url}
        # 来源按两位小数展示；0.00 或横杠不能确认有成交，也不能据此称为停牌。
        # 留存原表行以核对 row_count，但筛选器不允许它参与排名或行业样本合计。
        if _missing(turnover) or _num(turnover, "今日换手率") <= 0:
            row["quote_available"] = False
        yield row


def _table_caption(table):
    # 部分数据宝原文在表题后另排全角空白段。只跳过纯留白，不能越过说明、图像或另一张表。
    node = table.getprevious()
    while node is not None and node.tag == 'p' and not (node.tail or '').strip():
        label = _norm(node)
        if label:
            return label
        if len(node) or node.attrib:
            break
        node = node.getprevious()
    return ''


def _parse_article(raw, url, day):
    try:
        doc = html.fromstring(raw.decode("utf-8-sig"))
    except (UnicodeError, etree.ParserError, ValueError) as exc:
        raise FlowFeedError("原文不是有效 UTF-8 HTML") from exc
    body, title, stamp = _metadata(doc, url, day)
    sector, total, members = _article_context(body, day)
    rows, kinds = [], []
    for table in body.xpath('./table'):
        m = re.fullmatch(re.escape(sector) + r"行业资金(流入榜|流出榜|流向排名)", _table_caption(table))
        if not m or m[1] in kinds:
            raise FlowFeedError(f"{sector} 表与行业标题不一致/重复")
        kinds.append(m[1])
        rows.extend(_table_rows(table, sector, m[1], url, day))
    if set(kinds) not in ({"流入榜", "流出榜"}, {"流向排名"}) or not 0 < len(rows) <= members:
        raise FlowFeedError(f"{sector} 缺流入/流出榜或有效整排名，或超过所属股票数")
    proof = {"url": url, "title": title, "publisher": "证券时报网·数据宝（东方财富转载）",
             "published_at": stamp.isoformat(), "trade_date": day.isoformat(), "sector": sector,
             "industry_classification": "申万一级", "sector_net_yuan": total, "sector_members": members,
             "rank_tables": kinds, "row_count": len(rows), "funds_header": "主力资金流量（万元）"}
    return rows, proof


def _from_articles(day, urls, deadline, skip_bad=False):
    """skip_bad 只给栏目自动发现的候选用：逐篇不合格的排除并留原因，其余照常核验。"""
    if isinstance(urls, (str, bytes)):
        raise FlowFeedError("urls 必须是原文 URL 列表")
    urls = list(islice(urls, _MAX_ARTICLES + 1))
    if not 1 <= len(urls) <= _MAX_ARTICLES:
        raise FlowFeedError(f"须提供 1 到 {_MAX_ARTICLES} 篇同日行业原文")
    urls = [_article_url(u, day) for u in urls]
    if len(set(urls)) != len(urls):
        raise FlowFeedError("原文 URL 重复")

    def read_one(u):
        try:
            return _parse_article(_read(u, None, deadline), u, day)
        except FlowFeedError as exc:
            if skip_bad:
                return None, {"url": u, "reason": str(exc)}
            raise FlowFeedError(f"原文 {u}：{exc}") from exc

    parsed = _parallel(read_one, urls, deadline)
    skipped = [proof for items, proof in parsed if items is None]
    parsed = [pair for pair in parsed if pair[0] is not None]
    if not parsed:
        raise FlowFeedError("候选原文均未通过核验：" + "；".join(f"{s['url']}：{s['reason']}" for s in skipped))

    rows, articles, totals, seen = [], [], {}, set()
    for items, proof in parsed:
        sector = proof["sector"]
        if sector in totals:
            raise FlowFeedError(f"重复行业原文：{sector}")
        totals[sector] = proof["sector_net_yuan"]  # 来自各篇行业全文，不对榜单个股求和。
        articles.append(proof)
        for item in items:
            if item["code"] in seen:
                raise FlowFeedError(f"同榜/跨榜/跨行业代码重复：{item['code']}")
            seen.add(item["code"])
            rows.append(item)
    note = (f"仅已核验的 {len(articles)} 篇申万行业报道、{len(rows)} 只榜内个股；非沪深全市场/非主板全集。"
            "行业净额取原文全天值（有四舍五入，包含榜外股票及非主板）；未见行业/股票不作零。")
    evidence = dict(_evidence(day), articles=articles, units="表头万元×10000=元；涨跌幅为百分点")
    if skipped:
        note += f" 另有 {len(skipped)} 篇候选未通过核验、已排除，其行业不作零。"
        evidence["skipped_articles"] = skipped
    return {"as_of": day.isoformat(), "source": "证券时报·数据宝（东方财富转载）", "source_url": articles[0]["url"],
            "coverage": "partial", "coverage_note": note, "rows": rows, "sector_totals": totals,
            "evidence": evidence}


def fetch_articles(as_of: str, urls: Iterable[str]) -> dict:
    """读取指定目标日转载文章。原子验证：任何一篇失败都不悄悄返回缩水的结果。"""
    return _from_articles(_day(as_of), urls, time.monotonic() + 14)


def _discover(day, deadline):
    # 有界二分定位公司新闻栏目 17:00 前后的通常发稿窗口。仅取候选链接，正文才是证据。
    # 日期过早、窗口没有报道或栏目改动时，请提供 fetch_articles(as_of, urls) 的人工核对链接。
    target = int(datetime(day.year, day.month, day.day, 17, tzinfo=_SH).timestamp()) * 1_000_000
    pages, found = {}, set()

    def page(n):
        if n not in pages:
            j = _json(_NEWS, {"client": "web", "biz": "web_news_col", "column": 354, "page_index": n,
                              "page_size": 100, "order": 1, "req_trace": str(time.time_ns())}, deadline)
            data = j.get("data")
            if (j.get("code") != "1" or not isinstance(data, dict) or data.get("page_index") != n
                    or not isinstance(data.get("list"), list) or len(data["list"]) > 100):
                raise FlowFeedError(f"新闻栏目第 {n} 页错误或错页")
            stamps = []
            for entry in data["list"]:
                if not isinstance(entry, dict) or not isinstance(entry.get("showTime"), str):
                    raise FlowFeedError("新闻列表时间字段异常")
                stamp = entry["showTime"]
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", stamp):
                    raise FlowFeedError("新闻列表时间格式异常")
                # realSort 前十位是排序时间的 Unix 秒。二次编辑会变更 showTime，不能据此拒绝有序页。
                sort_key = str(entry.get("realSort", ""))
                if not re.fullmatch(r"[0-9]{16}", sort_key):
                    raise FlowFeedError("新闻列表缺少 realSort 排序键")
                stamps.append(int(sort_key))
                if (stamp[:10] == day.isoformat() and stamp[11:16] >= "15:00" and entry.get("mediaName") == "证券时报网"
                        and "申万所属行业" in (entry.get("summary") or "")
                        and any(s in (entry.get("title") or "") for s in _SECTORS)):
                    found.add(_article_url(f"{_ARTICLES}{entry.get('code')}.html", day))
            if stamps != sorted(stamps, reverse=True):
                raise FlowFeedError("新闻列表 realSort 非倒序")
            pages[n] = stamps
        return pages[n]

    lo, hi = 1, _NEWS_PAGES
    while lo < hi:
        mid = (lo + hi) // 2
        stamps = page(mid)
        if stamps and stamps[-1] > target:
            lo = mid + 1
        else:
            hi = mid
    for n in range(max(1, lo - 2), min(_NEWS_PAGES, lo + 2) + 1):
        page(n)
    if not found:
        raise FlowFeedError(f"未在有限的栏目发稿窗口找到 {day} 行业文章；可显式调用 fetch_articles(as_of, urls)")
    return sorted(found), sorted(pages)


def fetch_snapshot(as_of: str) -> dict:
    """日期只用于匹配有独立证据的收盘值，不填入未知/旧数据。均失败抛 FlowFeedError。"""
    day = _day(as_of)
    try:
        return _market_snapshot(day, time.monotonic() + 16)
    except FlowFeedError as exc:
        primary_error = str(exc)
    try:
        deadline = time.monotonic() + 18
        urls, checked = _discover(day, deadline)
        snapshot = _from_articles(day, urls, deadline, skip_bad=True)
    except FlowFeedError as exc:
        raise FlowFeedError(f"{day} 无可核收盘数据；东财全行情：{primary_error}；数据宝：{exc}") from exc
    snapshot["evidence"].update(primary_error=primary_error, discovery_url=_NEWS, discovery_column=354,
                                discovery_pages=checked)
    snapshot["coverage_note"] += f" 全行情不可用：{primary_error}；选用日更栏目发稿窗口找到的文章，不跨源拼接。"
    return snapshot
