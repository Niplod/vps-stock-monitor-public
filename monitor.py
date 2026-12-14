"""Poll the six VPS brands and email a single digest of new stock notices."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from email.message import EmailMessage
from functools import cache
from html import escape
import json
import logging
import os
from pathlib import Path
import smtplib
import ssl
from time import sleep
from urllib.parse import parse_qsl, urlsplit
from xml.etree import ElementTree

from curl_cffi import requests

import sources


STATE_PATH = Path(__file__).with_name("stock_state.json")
STATE_VERSION = 3
INVENTORY_KEYS = {
    sources.BWH_KEY, sources.CLOUDSILK_KEY, sources.SPARTAN_KEY, sources.ZGO_SPECIAL_KEY,
}
DISCOVERED_OFFERS = {sources.SPARTAN_KEY, sources.ZGO_SPECIAL_KEY}
CATALOG_KEYS = DISCOVERED_OFFERS | {sources.CLOUDSILK_KEY}
MINIMUM_PRICE_DROP = Decimal("0.10")
ECB_RATES_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"


def fetch(url):
    for attempt in range(2):
        try:
            response = requests.get(url, impersonate="chrome", timeout=(8, 14))
            response.raise_for_status()
            return sources.parse_html(response.content)
        except requests.RequestsError as exc:
            if attempt or getattr(exc.response, "status_code", None) == 403:
                raise
            sleep(1)


def web_listings(source, future, parse, args):
    try:
        page = future.result()
    except requests.RequestsError as exc:
        if source != sources.CLOUDSILK_KEY or getattr(exc.response, "status_code", None) != 403:
            raise
        listings = sources.cloudsilk_backup_products(fetch(sources.CLOUDSILK_BACKUP_URL))
        logging.info("%s：官网返回 HTTP 403，已用 PickMyVPS 核对套餐 B。", source)
        return listings, True
    return parse(page, *args), False


@cache
def ecb_rates():
    response = requests.get(ECB_RATES_URL, impersonate="chrome", timeout=(3, 6))
    response.raise_for_status()
    return ElementTree.fromstring(response.content)


def ecb_quote(currency):
    quote = ecb_rates().find(f".//{{*}}Cube[@currency='{currency}']")
    if quote is None:
        raise ValueError(f"欧洲央行参考汇率缺少 {currency} 报价")
    rate = Decimal(quote.attrib["rate"])
    if not rate.is_finite() or rate <= 0:
        raise ValueError(f"欧洲央行 {currency} 报价无效")
    return rate


def eur_usd_rate():
    return ecb_quote("USD")


def cny_usd_rate():
    return eur_usd_rate() / ecb_quote("CNY")


def migrate_state(raw):
    if raw.get("version", 1) not in {1, 2, STATE_VERSION}:
        raise ValueError("stock_state.json 的版本不受支持")
    inventory = {name: products for name, products in raw.get("inventory", {}).items() if name in INVENTORY_KEYS}
    cursors = {name: value for name, value in raw.get("telegram", {}).items() if name in sources.CHANNELS}
    if raw.get("version", 1) == 1:
        if sources.CLOUDSILK_KEY in inventory:
            inventory[sources.CLOUDSILK_KEY] = {
                pid: value for pid, value in inventory[sources.CLOUDSILK_KEY].items() if pid == "2"
            }
        if raw.get("dmit_latest_id") is not None:
            cursors.setdefault("dmitnews", raw["dmit_latest_id"])
    catalogs = {name: entries for name, entries in raw.get("catalogs", {}).items() if name in CATALOG_KEYS}
    return {"version": STATE_VERSION, "inventory": inventory, "telegram": cursors, "catalogs": catalogs}


def inventory_changes(previous, listings, track_absence=False):
    if previous is None:
        return {pid: listing.available for pid, listing in listings.items()}, []
    state = {pid: False for pid in previous} if track_absence else previous.copy()
    alerts = []
    for pid, listing in listings.items():
        if listing.available and previous.get(pid, not track_absence) is False:
            alerts.append(listing.offer)
        state[pid] = listing.available
    return state, alerts


def catalog_snapshot(listings):
    return {
        pid: {"name": listing.offer.name, "price": listing.price_text, "url": listing.offer.url,
              "available": listing.available, "eligible": listing.eligible}
        for pid, listing in listings.items()
    }


def canonical_link(url):
    parts = urlsplit(url)
    analytics = {"aff", "affiliate", "fbclid", "gclid", "ref"}
    query = sorted((key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                   if not (key.lower().startswith("utm_") or key.lower() in analytics))
    return parts.netloc.lower(), parts.path.rstrip("/"), tuple(query)


def price_drop(old_text, new_text):
    old = sources.prices(old_text)
    new = sources.prices(new_text)
    discounts = []
    for months in old.keys() & new.keys():
        if len(old[months]) != 1 or len(new[months]) != 1:
            continue
        old_currency, old_price = next(iter(old[months]))
        new_currency, new_price = next(iter(new[months]))
        if old_currency == new_currency:
            discounts.append((old_price - new_price) / old_price)
    return max(discounts, default=Decimal("0"))


def catalog_reasons(previous, listings):
    if previous is None:
        return {}
    reasons = {}
    for pid, listing in listings.items():
        if not (listing.eligible and listing.available):
            continue
        name = " ".join(listing.offer.name.casefold().split())
        url = canonical_link(listing.offer.url)
        old = previous.get(pid)
        if old is None:
            old = next((entry for entry in previous.values()
                        if " ".join(entry["name"].casefold().split()) == name
                        or canonical_link(entry["url"]) == url), None)
        if old is None or " ".join(old["name"].casefold().split()) != name:
            reasons[pid] = "新套餐"
        elif canonical_link(old["url"]) != url:
            reasons[pid] = "新特惠链接"
        else:
            discount = price_drop(old["price"], listing.price_text)
            if discount >= MINIMUM_PRICE_DROP:
                reasons[pid] = f"价格下调 {discount:.0%}"
    return reasons


def check_channel(channel, cursor):
    url = f"https://t.me/s/{channel}"
    messages = sources.telegram_messages(fetch(url), channel)
    latest = max(messages)
    if cursor is None:
        return latest, []
    # Telegram previews roll over. Backfill when more than one page arrived between checks.
    for _ in range(8):
        oldest = min(messages)
        if oldest <= cursor + 1:
            break
        earlier = sources.telegram_messages(fetch(f"{url}?before={oldest}"), channel)
        earlier = {pid: message for pid, message in earlier.items() if pid < oldest}
        if not earlier:
            break
        messages.update(earlier)
    else:
        if min(messages) > cursor + 1:
            logging.warning("%s：已达到本次历史分页上限", channel)
    alerts = []
    for pid, (body, links) in sorted(messages.items()):
        if pid > cursor:
            alerts.extend(sources.telegram_alerts(channel, pid, body, links, eur_usd_rate, cny_usd_rate))
    return max(cursor, latest), alerts


def test_offer():
    return sources.bwh_offer("156", "3 台（模拟）")


def format_email(offers, test=False):
    title = "VPS 库存监控 · 测试邮件" if test else "VPS 库存提醒"
    intro = "以下为一条模拟补货数据，用于验收邮件排版。" if test else f"本次共检测到 {len(offers)} 条提醒。"
    html = [
        '<div style="max-width:640px;margin:auto;padding:18px;background:#f1f5f9;'
        'color:#172033;font-family:Arial,Microsoft YaHei,sans-serif;font-size:14px;line-height:1.55">',
        f'<h2 style="margin:0 0 6px">{escape(title)}</h2>',
        f'<p style="margin:0 0 16px">{escape(intro)}</p>',
    ]
    plain = [title, intro]
    for offer in offers:
        rows = (
            ("品牌", offer.brand), ("年费", offer.annual), ("配置", offer.configuration),
            ("剩余库存", offer.stock), ("直达链接", offer.url),
        )
        html.append('<table style="width:100%;border-collapse:collapse;background:#fff;'
                    'border:1px solid #cad5e3;margin:0 0 16px"><tbody>')
        html.append('<tr><th colspan="2" scope="colgroup" style="text-align:left;padding:12px;'
                    f'background:#162e58;color:#fff">{escape(offer.name)}</th></tr>')
        plain.extend(("", offer.name))
        for label, value in rows:
            rendered = escape(value)
            if label == "直达链接":
                buttons = []
                for index, url in enumerate((offer.url, *offer.extra_urls), start=1):
                    if url == offer.message_url:
                        label_text = "查看频道原文"
                    elif offer.message_url:
                        label_text = f"正文链接 {index} · {urlsplit(url).hostname}"
                    else:
                        label_text = "打开订购页"
                    buttons.append(f'<a href="{escape(url)}" style="display:inline-block;background:#1c52a0;'
                                   'color:#fff;text-decoration:none;padding:6px 10px;margin:0 5px 5px 0;'
                                   f'border-radius:4px">{escape(label_text)}</a>')
                if offer.message_url and offer.message_url not in (offer.url, *offer.extra_urls):
                    buttons.append(f'<a href="{escape(offer.message_url)}">查看频道原文</a>')
                rendered = " ".join(buttons)
            html.append('<tr><th scope="row" style="width:6em;text-align:left;vertical-align:top;'
                        f'padding:8px;background:#eef3fb;border-top:1px solid #dee6ef">{label}</th>'
                        f'<td style="padding:8px;border-top:1px solid #dee6ef">{rendered}</td></tr>')
            plain.append(f"{label}　{value}")
            if label == "直达链接":
                plain.extend(offer.extra_urls)
        if offer.message_url and offer.message_url not in (offer.url, *offer.extra_urls):
            plain.append(f"频道原文　{offer.message_url}")
        html.append("</tbody></table>")
    html.append("</div>")
    return "".join(html), "\n".join(plain)


class MailDeliveryError(RuntimeError):
    """An SMTP failure summarized without addresses or server reply text."""


def required_mailbox():
    mailbox = os.environ.get("MAILBOX", "").strip()
    if not mailbox:
        raise RuntimeError("缺少环境变量 MAILBOX")
    return mailbox


def send_email(offers, test=False):
    mailbox = required_mailbox()
    password = os.environ.get("SMTP_PASS")
    if not password:
        raise RuntimeError("缺少环境变量 SMTP_PASS")
    try:
        message = EmailMessage()
        message["From"] = mailbox
        message["To"] = mailbox
        message["Subject"] = "VPS 库存监控 · 新版模板测试" if test else f"VPS 库存监控 · {len(offers)} 条提醒"
        html, plain = format_email(offers, test)
        message.set_content(plain)
        message.add_alternative(html, subtype="html")
        with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=25, context=ssl.create_default_context()) as smtp:
            smtp.login(mailbox, password)
            smtp.send_message(message)
    except Exception as exc:
        codes = set()
        if isinstance(exc, smtplib.SMTPResponseException):
            codes.add(exc.smtp_code)
        elif isinstance(exc, smtplib.SMTPRecipientsRefused):
            codes.update(reply[0] for reply in exc.recipients.values())
        numeric_codes = ", ".join(str(code) for code in sorted(code for code in codes if isinstance(code, int)))
        detail = f" (code={numeric_codes})" if numeric_codes else ""
        raise MailDeliveryError(f"{type(exc).__name__}{detail}") from None
    logging.info("QQ SMTP 已接受%s", "新版模板测试邮件" if test else f"合并提醒（{len(offers)} 条）")


def run_check():
    raw_state = json.loads(STATE_PATH.read_text(encoding="utf-8")) if STATE_PATH.exists() else {}
    state = migrate_state(raw_state)
    inventory = state["inventory"]
    cursors = state["telegram"]
    catalogs = state["catalogs"]
    alerts = []
    successful_sources = 0
    telegram_failed = False
    with ThreadPoolExecutor(max_workers=10) as pool:
        channels = {name: pool.submit(check_channel, name, cursors.get(name)) for name in sources.CHANNELS}
        web = [
            (sources.BWH_KEY, pid, pool.submit(fetch, sources.bwh_offer(pid).url), sources.bwh_product, (pid,))
            for pid in sources.BWH_PLANS
        ]
        web.extend((
            (sources.SPARTAN_KEY, "", pool.submit(fetch, sources.SPARTAN_URL), sources.spartan_products, (True,)),
            (sources.CLOUDSILK_KEY, "", pool.submit(fetch, sources.CLOUDSILK_URL), sources.cloudsilk_products, (True,)),
            (sources.ZGO_SPECIAL_KEY, "", pool.submit(fetch, sources.ZGO_SPECIAL), sources.zgo_products, ()),
        ))

        for source, product_id, future, parse, args in web:
            try:
                parsed, partial_catalog = web_listings(source, future, parse, args)
                listings = {
                    pid: replace(listing, eligible=False)
                    if listing.eligible and not sources.within_budget(
                        listing.price_text, eur_usd_rate, brand=listing.offer.brand,
                        name=listing.offer.name, cny_usd=cny_usd_rate,
                    )
                    else listing
                    for pid, listing in parsed.items()
                }
                eligible = {pid: listing for pid, listing in listings.items() if listing.eligible}
                compare_absence = source in DISCOVERED_OFFERS and source in catalogs
                inventory[source], changes = inventory_changes(inventory.get(source), eligible, compare_absence)
                if source in CATALOG_KEYS:
                    reasons = catalog_reasons(catalogs.get(source), listings)
                    events = set(changes)
                    for pid, reason in reasons.items():
                        offer = eligible[pid].offer
                        events.discard(offer)
                        alerts.append(replace(offer, name=f"{offer.name} · {reason}"))
                    alerts.extend(offer for offer in changes if offer in events)
                    snapshot = catalog_snapshot(listings)
                    if partial_catalog:
                        snapshot = catalogs.get(source, {}) | snapshot
                    catalogs[source] = snapshot
                    logging.info("%s：保存了 %d 条商品快照", source, len(listings))
                else:
                    alerts.extend(changes)
                in_stock = sum(listing.available for listing in eligible.values())
                logging.info("%s %s：%d 个符合条件的套餐，%d 个有货", source, product_id, len(eligible), in_stock)
                successful_sources += 1
            except Exception as exc:
                logging.warning("%s：跳过官网巡检，保留上次记录。%s",
                                f"{source} {product_id}".rstrip(), exc)
        for name, future in channels.items():
            try:
                cursors[name], changes = future.result()
                alerts.extend(changes)
                logging.info("Telegram %s：最新 ID %d，%d 条匹配提醒", name, cursors[name], len(changes))
                successful_sources += 1
            except Exception as exc:
                telegram_failed = True
                logging.error("Telegram %s：%s", name, exc)

    if not successful_sources:
        logging.error("全部监控源巡检失败，保留上次状态。")
        return 1
    if alerts:
        send_email(alerts)
    if inventory or cursors:
        serialized = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        temporary = STATE_PATH.with_suffix(".json.tmp")
        temporary.write_text(serialized, encoding="utf-8", newline="\n")
        temporary.replace(STATE_PATH)
        logging.info("已保存状态，本次提醒 %d 条。", len(alerts))
    return int(telegram_failed)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test-mail", action="store_true", help="只发送一封新版模板测试邮件")
    args = parser.parse_args()
    try:
        required_mailbox()
        if args.test_mail:
            send_email([test_offer()], test=True)
            return 0
        return run_check()
    except (OSError, ValueError, RuntimeError) as exc:
        logging.error("%s", exc)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
