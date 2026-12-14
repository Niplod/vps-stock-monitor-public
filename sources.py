"""Parse inventory pages and Telegram notices for the monitored VPS offers."""

from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup, NavigableString, Tag


ZGO_SPECIAL = "https://clients.zgovps.com/index.php?/cart/special-offer/"
ZGO_SPECIAL_KEY = "ZgoCloud Special Offer"
CLOUDSILK_URL = "https://cloudsilk.io/store/mei-guo-sheng-he-sai-da-lu-you-hua-bgp4837"
CLOUDSILK_KEY = "CloudSilk 圣何塞 4837"
CLOUDSILK_BACKUP_FILTER = {"region": "san-jose", "group": "美国圣何塞-大陆优化bgp"}
CLOUDSILK_BACKUP_URL = "https://stock.pickmyvps.com/store/cloudsilk?" + urlencode(CLOUDSILK_BACKUP_FILTER)
CLOUDSILK_BACKUP_MAX_AGE_MINUTES = 20
CLOUDSILK_PLAN_B_ID = "2"
CLOUDSILK_PLAN_B_NAME = "美国-大陆优化BGP-套餐B"
SPARTAN_URL = "https://billing.spartanhost.net/store/ddos-protected-ssd-e5-kvm-vps-seattle"
SPARTAN_KEY = "SpartanHost 西雅图 E5"
BWH_KEY = "搬瓦工 洛杉矶 DC1"

CHANNELS = ("dmitnews", "hostmonit", "v_ps_channel")
BWH_PLANS = {
    "156": ("BIGGERBOX-PRO", "$39/年", "CPU 1 核 / 内存 1 GB / 流量 1 TB / 带宽 2.5 Gbps / 洛杉矶 DC1 CN2 GIA + CMIN2"),
    "157": ("MEGABOX-PRO", "$49/年", "CPU 2 核 / 内存 2 GB / 流量 2 TB / 带宽 2.5 Gbps / 洛杉矶 DC1 CN2 GIA + CMIN2"),
    "131": ("THE PLAN v2", "$119/年", "CPU 2 核 / 内存 2 GB / 流量 2 TB / 带宽及线路以所选机房为准"),
    "147": ("THE PLAN 2024-06", "$99/年", "CPU 2 核 / 内存 2 GB / 流量 1 TB / 带宽 2.5 Gbps / 线路以所选机房为准"),
}
BWH_DISCOUNT = ("BWHCGLUKKB", Decimal("0.9322"))
SPARTAN_DISCOUNT = ("KVM20", Decimal("0.8"))
ANNUAL_LIMITS = {"$": Decimal("55"), "¥": Decimal("380")}
DMIT_LIMITS = {"$": Decimal("110"), "¥": Decimal("800")}
BWH_BRAND = re.compile(r"搬瓦工|(?<![a-z0-9])(?:Bandwagon\s*Host|BWH)(?![a-z0-9])", re.I)
BWH_THE_PLAN = re.compile(r"(?<![a-z0-9])THE\s*PLAN(?:\s+(v\d+|20\d{2}(?:-\d{2})?))?(?![a-z0-9])", re.I)
BWH_MINIBOX = re.compile(r"(?<![a-z0-9])MINI[\s-]*BOX", re.I)

WEST_COAST = re.compile(r"\blos\s*angeles\b|\bLA(?:X)?\b|美西|洛杉矶|洛杉磯", re.I)
OTHER_REGIONS = re.compile(r"frankfurt|falkenstein|germany|hong\s*kong|tokyo|osaka|japan|德国|德國|香港|日本", re.I)
ZGO_ISP = re.compile(r"\bISP\s+VPS\b", re.I)
SMALL_TRANSFER = re.compile(r"\b500\s*G(?:B|iB)?\s*(?:[/／]\s*(?:mo|month|月)|(?:monthly\s+)?(?:transfer|traffic|bandwidth)|流量)"
                            r"|(?:流量|transfer|traffic|bandwidth)\s*[:：]?\s*500\s*G", re.I)
OUT = re.compile(r"out\s+of\s+stock|sold\s+out|缺[货貨]|售[罄完]|[无無][货貨]", re.I)
STOCK_COUNT = re.compile(
    r"(?<![\d.])(\d+)\s*(?:(?:台|个|件)\s*)?(?:可用|available\b|in\s+stock\b)"
    r"|(?:剩余库存|库存|剩余)\s*[:：]\s*(\d+)",
    re.I,
)
DMIT_ALLOW = re.compile(
    r"(?<![a-z0-9])(?:WEE|CORONA|MALIBU|FONTANA|PALM\s*SPRING|LAX\.(?:(?:AS3|AN4)\.)?(?:EB|Pro))(?![a-z0-9])",
    re.I,
)
DMIT_DENY = re.compile(
    r"(?<![a-z0-9])(?:T1|HKG|TYO|AN5|sPro|TINY|STARTER|MINI|MICRO|"
    r"LAX[.\s-]+(?:(?:AS3|AN4)[.\s-]+)?Pro[.\s-]+WEE)(?![a-z0-9])",
    re.I,
)
DMIT_BRAND = re.compile(r"(?<![a-z0-9])DMIT(?![a-z0-9])", re.I)
VPS_LOCATION = re.compile(r"(?<![a-z])(?:SJC|San[\s-]+Jos[eé])(?![a-z])|圣何塞|聖何塞", re.I)
VPS_EVENT = re.compile(
    r"(?<![a-z])(?:Mini|Special(?:s)?|Restock(?:s|ed|ing)?|Christmas|Promo(?:tion)?)(?![a-z])|补货|補貨|圣诞|聖誕",
    re.I,
)
HTTP_LINK = re.compile(r"https?://[^\s<>\"“”‘’。，；！？、【】《》]+", re.I)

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


@dataclass(frozen=True)
class Offer:
    brand: str
    name: str
    annual: str
    configuration: str
    stock: str
    url: str
    message_url: str = ""
    extra_urls: tuple[str, ...] = ()


@dataclass(frozen=True)
class Listing:
    available: bool
    offer: Offer
    price_text: str = ""
    eligible: bool = True


def parse_html(content):
    return BeautifulSoup(content.decode("utf-8-sig", errors="replace"), "html.parser")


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


def within_budget(text, eur_usd=None, *, brand="", name="", cny_usd=None):
    """Check published prices, using the longest billing period for each currency."""
    limits = DMIT_LIMITS if brand == "DMIT" else ANNUAL_LIMITS
    if brand == "搬瓦工":
        maximum = Decimal("120" if BWH_THE_PLAN.search(name) else "110")
        limits = {"$": maximum}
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


def annual_price(text, coupon=None):
    choices = prices(text)
    if not choices:
        return "来源未公开年费"
    months = max(choices)
    if len(choices[months]) != 1:
        return "来源列有多个价格，请查看原文或订购页"
    symbol, amount = next(iter(choices[months]))
    annual = amount * (12 // months)
    price = f"{symbol}{annual:.2f}/年"
    if months != 12:
        cycle = {1: "月付", 3: "季付", 6: "半年付"}[months]
        price = f"约合年费 {symbol}{annual:.2f}（按{cycle}换算）"
    if coupon:
        code, multiplier = coupon
        discounted = (annual * multiplier).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        price += f" · 优惠码 {code}，折后约 {symbol}{discounted:.2f}/年"
    return price


def configuration(text, default_route=""):
    fields = []
    for label, pattern in SPEC_FIELDS:
        values = list(dict.fromkeys(match.group() for match in re.finditer(pattern, text, re.I)))
        if label != "线路":
            values = values[:1]
        value = " + ".join(values)
        if label == "线路" and default_route:
            value = default_route
        fields.append((label, value))
    if not any(value for _, value in fields):
        return "来源未公开配置"
    return " / ".join(f"{label} {value or '未公开'}" for label, value in fields)


def count_from(text):
    match = STOCK_COUNT.search(text)
    return int(match[1] or match[2]) if match else None


def stock_label(available, count):
    if count is not None:
        return f"{count} 台"
    return "有货（页面未公开具体数量）" if available else "缺货"


def order_link(url, link):
    target = urljoin(url, link)
    parts = urlsplit(target)
    if parts.scheme != "https" or parts.hostname != urlsplit(url).hostname:
        raise ValueError("订购链接不在商家站点")
    return target


def bwh_offer(pid, stock="频道补货公告", message_url="", price_text=""):
    name, price, specs = BWH_PLANS[pid]
    url = f"https://bwh81.net/cart.php?a=add&pid={pid}"
    return Offer("搬瓦工", name, annual_price(price_text or price, BWH_DISCOUNT), specs, stock, url, message_url)


def bwh_product(page, pid):
    text = page.get_text(" ", strip=True)
    if not any(re.search(r"shopping cart|购物车|購物車|configure product", heading.get_text(" ", strip=True), re.I)
               for heading in page.select("h1,h2,title")):
        raise ValueError("未识别到搬瓦工购物车")
    count = count_from(text)
    available = not OUT.search(text) and count != 0
    if available and re.search(r"oops, there.s a problem|your cart is empty|invalid product|access denied", text, re.I):
        raise ValueError("搬瓦工返回异常购物车")
    billing = page.select('select[name="billingcycle"] option, input[name="billingcycle"] + label')
    displayed_price = " · ".join(option.get_text(" ", strip=True) for option in billing)
    price = displayed_price if prices(displayed_price) else BWH_PLANS[pid][1]
    eligible = not (BWH_MINIBOX.search(BWH_PLANS[pid][0]) or SMALL_TRANSFER.search(text))
    return {pid: Listing(available, bwh_offer(pid, stock_label(available, count), price_text=price), price, eligible)}


def dmit_matches(text):
    if DMIT_DENY.search(text):
        return []
    return list(dict.fromkeys(name.upper() for name in DMIT_ALLOW.findall(text)))


def zgo_products(page):
    forms = page.select('form:has(input[name="action"][value="add"])')
    if not forms:
        content = page.get_text(" ", strip=True)
        if re.search(r"\b(?:no products(?: found| available)?|no services available)\b|暂无商品", content, re.I):
            return {}
        raise ValueError("找不到 ZgoCloud 商品表单")
    products = {}
    for form in forms:
        name_node = form.select_one("strong")
        if not name_node:
            raise ValueError("ZgoCloud 商品名称缺失")
        name = name_node.get_text(" ", strip=True)
        specs = " ".join(node.get_text(" ", strip=True) for node in form.select("li"))
        prices_text = " · ".join(option.get_text(" ", strip=True) for option in form.select('select[name="cycle"] option'))
        eligible = bool(WEST_COAST.search(name)) and not (
            OTHER_REGIONS.search(name) or ZGO_ISP.search(name) or SMALL_TRANSFER.search(specs)
        )
        product_id = form.select_one('input[name="id"][value]')
        button = form.select_one('button[type="submit"]')
        if not (product_id and product_id["value"].isascii() and product_id["value"].isdecimal() and button):
            raise ValueError(f"ZgoCloud 商品字段不全：{name}")
        status = button.get_text(" ", strip=True)
        text = form.get_text(" ", strip=True)
        count = count_from(text)
        if OUT.search(text) or count == 0:
            available = False
        elif not button.has_attr("disabled") and "disabled" not in button.get("class", []) and status.lower() in {
            "continue", "order now", "add to cart", "继续", "立即订购",
        }:
            available = True
        else:
            raise ValueError(f"ZgoCloud 未知库存标记：{name}")
        pid = product_id["value"]
        checkout = form.select_one('a[href*="action=add"], a[href*="/order/"], a[href*="/store/"]')
        direct = order_link(ZGO_SPECIAL, checkout["href"]) if checkout else f"{ZGO_SPECIAL}&action=add&id={pid}"
        offer = Offer("ZgoCloud", name, annual_price(prices_text), configuration(specs),
                      stock_label(available, count), direct)
        products[pid] = Listing(available, offer, prices_text, eligible)
    return products


def whmcs_cards(page):
    cards = page.select("#products .product[id]")
    if not cards:
        raise ValueError("找不到 WHMCS 商品卡片")
    return cards


def whmcs_listing(card, name, brand, url, route, coupon=None, eligible=True):
    order = card.select_one('footer a[id$="-order-button"][href]')
    count = count_from(card.get_text(" ", strip=True))
    unavailable = count == 0 or bool(OUT.search(card.get_text(" ", strip=True)))
    if not order and not unavailable:
        raise ValueError(f"{brand} 未知库存标记：{name}")
    if order:
        unavailable |= (
            order.has_attr("disabled")
            or order.get("aria-disabled") == "true"
            or "disabled" in order.get("class", [])
        )
    pricing = card.select_one(".product-pricing")
    details = card.select_one(".product-desc")
    price_text = pricing.get_text(" ", strip=True) if pricing else ""
    offer = Offer(
        brand, name, annual_price(price_text, coupon),
        configuration(details.get_text(" ", strip=True) if details else "", route),
        stock_label(not unavailable, count), order_link(url, order["href"]) if order else url,
    )
    return Listing(not unavailable, offer, price_text, eligible)


def cloudsilk_products(page, include_all=False):
    products = {}
    for card in whmcs_cards(page):
        title = card.select_one("header > span:not(.qty)")
        if not title:
            raise ValueError("CloudSilk 商品名称缺失")
        name = title.get_text(" ", strip=True)
        eligible = bool(re.search(r"套餐\s*[BＢ](?![A-Z0-9])", name, re.I))
        if eligible or include_all:
            products[card["id"].removeprefix("product")] = whmcs_listing(
                card, name, "CloudSilk", CLOUDSILK_URL, "圣何塞 4837", eligible=eligible,
            )
    return products


def cloudsilk_backup_products(page):
    detection = page.select_one(".detection.is-ok .detection-when")
    freshness = detection.get_text(" ", strip=True) if detection else ""
    age = re.fullmatch(r"最后检测\s*(?:刚刚|(\d+)\s*(分钟|秒)前)", freshness)
    if not age or (age[2] == "分钟" and int(age[1]) > CLOUDSILK_BACKUP_MAX_AGE_MINUTES):
        raise ValueError("PickMyVPS 库存检测异常或数据已过期")

    candidates = []
    for card in page.select("#plans a.plan-card[href]"):
        title = card.select_one(".plan-card-title")
        if not title or title.get_text(strip=True) != CLOUDSILK_PLAN_B_NAME:
            continue
        filters = parse_qs(urlsplit(card["href"]).query)
        if any(filters.get(key) != [value] for key, value in CLOUDSILK_BACKUP_FILTER.items()):
            continue
        if any(tag.get_text(strip=True) == "4837" for tag in card.select(".tag.is-line")):
            candidates.append(card)
    if len(candidates) != 1:
        raise ValueError("PickMyVPS 未找到唯一的 CloudSilk 圣何塞 4837 套餐 B")

    card = candidates[0]
    status = card.select_one(".stock")
    stock_text = status.get_text(strip=True) if status else ""
    pricing = card.select_one(".price-main")
    price_text = pricing.get_text(" ", strip=True) if pricing else ""
    if stock_text not in {"有货", "售罄"} or not prices(price_text):
        raise ValueError("PickMyVPS 套餐 B 的库存状态或价格无法识别")

    available = stock_text == "有货"
    specs = [item.get_text(" ", strip=True) for item in card.select(".plan-card-cells > div")]
    offer = Offer(
        "CloudSilk", CLOUDSILK_PLAN_B_NAME, annual_price(price_text),
        " / ".join([*specs, "圣何塞 4837"]),
        f"{stock_label(available, None)} · PickMyVPS",
        f"{CLOUDSILK_URL}/mei-guo-tao-can-b",
    )
    return {CLOUDSILK_PLAN_B_ID: Listing(available, offer, price_text)}


def spartan_products(page, include_all=False):
    products = {}
    for card in whmcs_cards(page):
        title = card.select_one("header > span:not(.qty)")
        pricing = card.select_one(".product-pricing")
        if not (title and pricing):
            raise ValueError("SpartanHost 商品字段不全")
        monthly = prices(pricing.get_text(" ", strip=True)).get(1, set())
        eligible = any(symbol == "$" and amount <= Decimal("6") for symbol, amount in monthly)
        if not eligible and not include_all:
            continue
        name = title.get_text(" ", strip=True)
        products[card["id"].removeprefix("product")] = whmcs_listing(
            card, name, "SpartanHost", SPARTAN_URL, "西雅图 4837", SPARTAN_DISCOUNT, eligible=eligible,
        )
    return products


def body_links(node):
    urls = {}
    for item in node.descendants:
        if isinstance(item, Tag) and item.name == "a" and item.get("href"):
            candidates = [item["href"].strip()]
        elif isinstance(item, NavigableString):
            candidates = [match.group().rstrip(".,;!?)\uFF09]") for match in HTTP_LINK.finditer(str(item))]
        else:
            continue
        for link in candidates:
            try:
                url = urlsplit(link)
                if url.scheme.lower() in {"http", "https"} and url.hostname:
                    urls.setdefault(link, None)
            except ValueError:
                continue
    return list(urls)


def telegram_messages(page, channel):
    messages = {}
    for message in page.select(f'[data-post^="{channel}/"]'):
        post_id = message["data-post"].partition("/")[2]
        if not post_id.isdecimal():
            continue
        node = message.select_one(".tgme_widget_message_text")
        body = node.get_text(" ", strip=True) if node else ""
        links = body_links(node) if node else []
        messages[int(post_id)] = (body, links)
    if not messages:
        raise ValueError("找不到 Telegram 频道消息")
    return messages


def prioritize_order_links(links):
    def order_rank(link):
        parts = urlsplit(link)
        query = parse_qs(parts.query)
        if (parts.hostname == "act.dmithost.net" or "pid" in query
                or "add" in query.get("a", ()) or "add" in query.get("action", ())):
            return 2
        return int(bool(re.search(r"/(?:cart|checkout|order|buy)(?:[/.]|$)", parts.path, re.I)))

    return sorted(links, key=order_rank, reverse=True)


def telegram_alerts(channel, post_id, text, links, eur_usd=None, cny_usd=None):
    dmit_names = []
    bwh_names = []
    bwh_match = False
    the_plan = None
    is_vps = channel == "v_ps_channel" and VPS_LOCATION.search(text) and VPS_EVENT.search(text)
    if channel == "dmitnews" or (channel == "hostmonit" and DMIT_BRAND.search(text)):
        dmit_names = dmit_matches(text)
    if channel == "hostmonit" and not (BWH_MINIBOX.search(text) or SMALL_TRANSFER.search(text)):
        bwh_names = re.findall(r"BIGGERBOX|MEGABOX", text, re.I)
        headline = re.split(r"💰|(?:US\$|\$|€|[¥￥])\s*\d", text, maxsplit=1)[0]
        if not bwh_names and BWH_BRAND.search(headline):
            the_plan = BWH_THE_PLAN.search(headline)
        bwh_match = bwh_names or ("搬瓦工" in text and re.search(r"限量|补货|補貨|DC1", text, re.I))
    if not (dmit_names or bwh_match or the_plan or is_vps):
        return []

    count = count_from(text)
    if channel == "hostmonit" and count is None:
        number = re.search(r"[🟢🔴🛒]\s*(\d+)(?![\d.])", text)
        count = int(number[1]) if number else None
    if count is None:
        stock = "频道补货公告"
    else:
        stock = f"{count} 台（频道公告）"
    message_url = f"https://t.me/{channel}/{post_id}"
    links = prioritize_order_links(links)
    url = links[0] if links else message_url
    extra_urls = tuple(links[1:])
    offers = []
    if bwh_names:
        names = {name.upper() for name in bwh_names}
        offers.extend(replace(bwh_offer(pid, stock, message_url), url=url, extra_urls=extra_urls)
                      for pid, (name, price, _) in BWH_PLANS.items()
                      if name.partition("-")[0] in names
                      and within_budget(price, eur_usd, brand="搬瓦工", name=name, cny_usd=cny_usd)
                      and within_budget(text, eur_usd, brand="搬瓦工", name=name, cny_usd=cny_usd))
    elif the_plan or bwh_match:
        name = "限量活动公告"
        if the_plan:
            version = the_plan[1]
            name = f"THE PLAN {version.lower()}" if version else "THE PLAN"
        if (not the_plan or count != 0) and within_budget(text, eur_usd, brand="搬瓦工", name=name, cny_usd=cny_usd):
            offers.append(Offer("搬瓦工", name, annual_price(text, BWH_DISCOUNT), configuration(text),
                                stock, url, message_url, extra_urls))
    if (dmit_names and not (channel == "hostmonit" and count == 0)
            and within_budget(text, eur_usd, brand="DMIT")):
        offers.append(Offer("DMIT", " / ".join(dmit_names), annual_price(text), configuration(text),
                            stock, url, message_url, extra_urls))
    if is_vps and within_budget(text, eur_usd):
        offers.append(Offer("V.PS", "圣何塞活动公告", annual_price(text), configuration(text),
                            stock, url, message_url, extra_urls))
    return offers
