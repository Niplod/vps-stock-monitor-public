"""Fixed, vendor-owned order pages. No discovery from messages or aggregators."""

from dataclasses import dataclass
from decimal import Decimal
import re
from urllib.parse import parse_qsl, urljoin, urlsplit

from bs4 import BeautifulSoup


BWH = "搬瓦工"
DMIT = "DMIT"
HOSTS = {
    BWH: ("bwh81.net", "bandwagonhost.com", "bwh88.net", "bwh89.net"),
    DMIT: ("dmit.io", "www.dmit.io"),
}
FALLBACK = "以官网下单页为准"


@dataclass(frozen=True)
class Plan:
    brand: str
    pid: str
    name: str

    @property
    def url(self):
        return f"https://{HOSTS[self.brand][0]}/cart.php?a=add&pid={self.pid}"


PLANS = (
    Plan(BWH, "156", "BIGGERBOX-PRO"),
    Plan(BWH, "157", "MEGABOX-PRO"),
    Plan(BWH, "151", "MINIBOX"),
    Plan(BWH, "153", "POWERBOX"),
    Plan(BWH, "129", "THE PLAN 2023"),
    Plan(BWH, "131", "THE PLAN v2"),
    Plan(BWH, "144", "THE PLAN 2024"),
    Plan(BWH, "147", "THE PLAN 2024-06"),
    Plan(DMIT, "183", "LAX.Pro.WEE"),
    Plan(DMIT, "186", "LAX.Pro.MALIBU"),
    Plan(DMIT, "188", "LAX.EB.WEE"),
    Plan(DMIT, "218", "LAX.EB.CORONA"),
)


def official_cart(plan, url, *, configure=False):
    """Reject ambiguous paths, hosts, credentials, ports, duplicate keys and other PIDs."""
    if plan not in PLANS or re.search(r"[\s\\#%]", url):
        return False
    try:
        parts = urlsplit(url)
        if (parts.scheme != "https" or parts.netloc not in HOSTS[plan.brand]
                or parts.path != "/cart.php"):
            return False
        pairs = parse_qsl(parts.query, strict_parsing=True, keep_blank_values=True)
    except ValueError:
        return False
    query = dict(pairs)
    if len(query) != len(pairs):
        return False
    if query == {"a": "add", "pid": plan.pid}:
        return True
    # A fresh session has exactly one product. WHMCS redirects to its configuration.
    return (configure and query.get("a") == "confproduct"
            and query.keys() <= {"a", "i", "pid"}
            and query.get("i", "0") == "0" and query.get("pid", plan.pid) == plan.pid)


@dataclass(frozen=True)
class Offer:
    plan: Plan
    annual: str
    configuration: str
    stock: str


@dataclass(frozen=True)
class Result:
    available: bool | None
    reason: str
    offer: Offer | None = None


UNKNOWN = Result(None, "状态不明")
OUT = re.compile(r"out[\s-]*of[\s-]*stock|sold[\s-]*out|not in stock|no stock|"
                 r"缺\s*[货貨]|售\s*[罄完]|[无無][货貨]|库存不足|暂[无無]库存|已抢光", re.I)
BLOCKED = re.compile(r"just a moment|checking your browser|verify (?:that )?you are human|"
                     r"attention required|access denied|enable javascript and cookies|"
                     r"cloudflare (?:challenge|ray id)|service unavailable|maintenance|维护中|安全验证|人机验证", re.I)
RESTRICTED = re.compile(r"invite (?:code )?required|invitation (?:code )?required|"
                        r"invite.only|waitlist|pre.order|需要邀请码|仅限邀请|预约购买", re.I)
BUY = re.compile(r"(?:add to cart|continue(?: to cart)?|order now|checkout|加入购物车|"
                 r"添加到购物车|立即订购|立即购买|继续|下一步)(?:\s*[»›→])?", re.I)
STOCK_COUNT = re.compile(
    r"(?<![\d.])(\d+)\s*(?:(?:台|个|件)\s*)?(?:可用|available\b|in\s+stock\b)"
    r"|(?:剩余库存|库存|\bstock|\bremaining)\s*[:：]\s*(\d+)",
    re.I,
)

CYCLES = {
    6: r"semi[-\s]?annual(?:ly)?|half[-\s]?year(?:ly)?|半年|每六个月",
    12: r"annual(?:ly)?|year(?:ly)?|yr|每年|年付|一年|年",
    3: r"quarter(?:ly)?|qtr|每季度|一季度|季度|季付|每季|季",
    1: r"month(?:ly)?|mo|每月|月付|一月|月",
}
CYCLE_PATTERN = "|".join(f"(?P<m{months}>{terms})" for months, terms in CYCLES.items())
CURRENCY = r"US\$|CN[¥￥]|\$|€|[¥￥]|USD|EUR|CNY|RMB|美元|欧元|人民币|元"
AMOUNT = r"(?:(?P<prefix>" + CURRENCY + r")\s*)?(?P<amount>\d+(?:,\d{3})*(?:\.\d{1,2})?)\s*(?P<suffix>" + CURRENCY + r")?"
PRICE_AFTER = re.compile(
    rf"(?<![\d.,-]){AMOUNT}\s*(?:[/／·]\s*|per\s+)?(?:{CYCLE_PATTERN})(?![a-z])", re.I
)
PRICE_BEFORE = re.compile(
    rf"(?<![a-z])(?:{CYCLE_PATTERN})(?![a-z])\s*(?:[:：=]\s*)?{AMOUNT}(?![\d.,])", re.I
)
CURRENCY_SYMBOLS = {
    "US$": "$", "USD": "$", "美元": "$",
    "EUR": "€", "欧元": "€",
    "CNY": "¥", "RMB": "¥", "CN¥": "¥", "CN￥": "¥", "￥": "¥", "人民币": "¥", "元": "¥",
}

SPEC_FIELDS = (
    ("CPU", r"\b\d+\s*(?:vCPUs?|(?:CPU\s+)?v?cores?)\b|\d+\s*核(?:心)?"),
    ("内存", r"\b\d+(?:\.\d+)?\s*(?:GiB|MiB|GB|MB|G|M)\s*(?:(?:DDR[345]|ECC)\s*)*(?:RAM\b|memory\b|内存)"
             r"|(?:内存|RAM|Memory)\s*[:：]\s*\d+(?:\.\d+)?\s*(?:GiB|MiB|GB|MB|G|M)"),
    ("流量", r"\b\d+(?:\.\d+)?\s*(?:TiB|GiB|TB|GB|T|G)\s*(?:/\s*(?:month|mo)\b|"
             r"(?:monthly\s+)?(?:transfer|traffic|bandwidth)\b|流量|每月)|"
             r"(?:每月流量|流量|transfer|traffic)\s*[:：]\s*\d+(?:\.\d+)?\s*(?:TiB|GiB|TB|GB|T|G)"),
    ("带宽", r"(?<![\d.])\d+(?:\.\d+)?\s*[GM]\s*(?:bps|b/s)(?![a-z])"),
    ("线路", r"CN2\s*(?:GIA|GT)|CMIN2|CTGNET|AS\s*(?:4837|9929|58453)|"
             r"(?<!\d)(?:4837|9929)(?!\d)|CUP|China\s+Optimi[sz]ed|大陆优化|中国优化"),
)


def prices(text):
    """Read explicit price/cycle pairs, retaining currency and billing period."""
    result = {}
    seen_amounts = set()
    for pattern in (PRICE_AFTER, PRICE_BEFORE):
        for match in pattern.finditer(text):
            currency = match["suffix"] or match["prefix"]
            amount_span = match.span("amount")
            if not currency or amount_span in seen_amounts:
                continue
            seen_amounts.add(amount_span)
            symbol = CURRENCY_SYMBOLS.get(currency.upper(), currency)
            months = next(months for months in CYCLES if match[f"m{months}"])
            amount = Decimal(match["amount"].replace(",", ""))
            if amount > 0:
                result.setdefault(months, set()).add((symbol, amount))
    return result


def within_budget(text, plan, eur_usd=None, cny_usd=None):
    maximum = Decimal("120" if plan.name.startswith("THE PLAN") else "110")
    limits = {"$": maximum}
    if plan.brand == DMIT:
        limits["¥"] = Decimal("800")
    choices = prices(text)
    checked = set()
    for months in sorted(choices, reverse=True):
        by_currency = {}
        for symbol, amount in choices[months]:
            by_currency.setdefault(symbol, []).append(amount)
        for symbol, amounts in by_currency.items():
            if symbol in checked:
                continue
            checked.add(symbol)
            annual = max(amounts) * (12 // months)
            if symbol not in limits:
                exchange_rate = eur_usd if symbol == "€" else cny_usd
                if exchange_rate is None:
                    raise ValueError(f"{symbol} 标价缺少美元参考汇率")
                annual *= exchange_rate()
                symbol = "$"
            if annual > limits[symbol]:
                return False
    return True


def annual_price(text):
    choices = prices(text)
    if not choices:
        return FALLBACK
    months = max(choices)
    if len(choices[months]) != 1:
        return FALLBACK
    symbol, amount = next(iter(choices[months]))
    annual = amount * (12 // months)
    price = f"{symbol}{annual:.2f}/年"
    if months != 12:
        cycle = {1: "月付", 3: "季付", 6: "半年付"}[months]
        price = f"约合年费 {symbol}{annual:.2f}（按{cycle}换算）"
    return price


def configuration(text):
    fields = []
    for label, pattern in SPEC_FIELDS:
        values = list(dict.fromkeys(match.group() for match in re.finditer(pattern, text, re.I)))
        if label != "线路":
            values = values[:1]
        value = " + ".join(values)
        fields.append((label, value))
    if not any(value for _, value in fields):
        return FALLBACK
    return " / ".join(f"{label} {value or '未公开'}" for label, value in fields)


def matches_name(plan, label):
    # Accept vendor punctuation, SKU suffixes and AS3. Never accept a generic VPS title.
    if plan.brand == DMIT:
        _, route, tier = plan.name.split(".")
        pattern = rf"LAX[. -]+(?:AS3[. -]+)?{route}[. -]+{tier}"
    elif plan.name.startswith("THE PLAN"):
        pattern = r"THE[ _-]*PLAN"
        edition = re.search(r"\b(v2|202[34](?:-06)?)\b", label, re.I)
        if edition and not plan.name.lower().endswith(edition[1].lower()):
            return False
    else:
        pattern = plan.name.replace("-", r"[ _-]+")
    return bool(re.search(rf"(?<![A-Za-z0-9]){pattern}(?![A-Za-z0-9])", label, re.I))


def enabled(tag):
    for node in (tag, *tag.parents):
        classes = {s.lower() for s in node.get("class", ())}
        if (node.has_attr("disabled") or node.has_attr("hidden") or node.has_attr("inert")
                or node.get("aria-disabled") == "true" or node.get("aria-hidden") == "true"
                or classes & {"disabled", "hidden", "d-none", "invisible"}
                or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", node.get("style", ""), re.I)):
            return False
    return True


def order_form(page, url, plan):
    if page.select_one("base[href]"):
        return None
    for form in page.select("form"):
        if form.get("method", "").lower() != "post":
            continue
        target = urljoin(url, form.get("action") or url)
        if not official_cart(plan, target, configure=True):
            continue
        if any(x.get("value") != plan.pid for x in form.select('[name="pid"]')):
            continue
        labels = form.select(".cartbox strong, .product-info h2, .product-title, "
                             ".product-name, h1, h2, h3, h4")
        titles = [tag.get_text(" ", strip=True) for tag in labels if enabled(tag)]
        if not any(matches_name(plan, title) for title in titles):
            continue
        if any(re.search(r"\b(?:TINY|STARTER|MICRO|MINI|REGULAR)\b", title, re.I) for title in titles):
            continue
        for button in form.select('input[type="submit"], button[type="submit"], button:not([type])'):
            label = button.get_text(" ", strip=True) or button.get("value", "").strip()
            if (enabled(button) and BUY.fullmatch(label) and not button.has_attr("formaction")
                    and not button.has_attr("form")):
                return form
    return None


def parse_order(plan, url, content, eur_usd=None, cny_usd=None):
    if not official_cart(plan, url, configure=True):
        return UNKNOWN
    page = BeautifulSoup(content, "html.parser")
    text = " ".join(page.stripped_strings)
    if (BLOCKED.search(text) or page.select_one(
            '#challenge-form, #cf-wrapper, .cf-turnstile, .g-recaptcha, '
            'script[src*="challenge-platform"], meta[http-equiv="refresh" i]')):
        return Result(None, "验证或维护页")
    if OUT.search(text):
        return Result(False, "缺货")
    if (any(int(m[1] or m[2]) == 0 for m in STOCK_COUNT.finditer(text))
            or re.search(r"(?<![\d.])0\s*(?:台|件|个)?\s*(?:可用|剩余|left\b)", text, re.I)):
        return Result(False, "库存为零")
    if RESTRICTED.search(text):
        return Result(None, "购买资格受限")
    form = order_form(page, url, plan)
    if form is None:
        return UNKNOWN
    details = " ".join(form.stripped_strings)
    counts = {int(m[1] or m[2]) for m in STOCK_COUNT.finditer(details)}
    cycles = form.select('select[name="billingcycle"] option, input[name="billingcycle"]')
    annual = [x for x in cycles if enabled(x) and x.get("value", "").lower() == "annually"]
    if cycles and not annual:
        return Result(None, "年付不可选")
    price_text = " ".join(x.get_text(" ", strip=True) for x in annual)
    if price_text and not prices(price_text):
        price_text += " Annually"
    if not prices(price_text):
        price_text = details
    if plan.brand == DMIT and not annual and 12 not in prices(price_text) and not re.search(
            r"\bannually\b|年付", details, re.I):
        return Result(None, "年付未确认")
    if not within_budget(price_text, plan, eur_usd, cny_usd):
        return Result(None, "超过预算")
    stock = f"{counts.pop()} 台" if len(counts) == 1 else "有货（页面未公开具体数量）"
    offer = Offer(plan, annual_price(price_text), configuration(details), stock)
    return Result(True, "可以下单", offer)
