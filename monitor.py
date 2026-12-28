"""Check limited DMIT and BandwagonHost plans directly at the official cart."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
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
from urllib.parse import urljoin
from xml.etree import ElementTree

from curl_cffi import requests

import sources


STATE_PATH = Path(__file__).with_name("stock_state.json")
BEIJING = timezone(timedelta(hours=8))
ECB_RATES_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"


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


def check_order(plan):
    # Each PID gets an empty, isolated cart. Never POST or automatically follow redirects.
    try:
        url = plan.url
        with requests.Session(impersonate="chrome") as session:
            for hop in range(3):
                if not sources.official_cart(plan, url, configure=hop > 0):
                    return sources.UNKNOWN
                response = session.get(url, allow_redirects=False, timeout=(5, 10))
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    if not location:
                        return sources.UNKNOWN
                    url = urljoin(url, location)
                    continue
                if response.status_code != 200:
                    return sources.Result(None, f"HTTP {response.status_code}")
                if response.headers.get("cf-mitigated") == "challenge":
                    return sources.UNKNOWN
                return sources.parse_order(plan, url, response.content.decode("utf-8-sig", "replace"),
                                           eur_usd_rate, cny_usd_rate)
        return sources.UNKNOWN
    except Exception as exc:
        return sources.Result(None, type(exc).__name__)


def test_offer():
    return sources.Offer(sources.PLANS[0], sources.FALLBACK, "模拟配置", "模拟有货")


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
        plan = offer.plan
        if not sources.official_cart(plan, plan.url):
            raise ValueError("订购链接不在白名单")
        rows = (
            ("品牌", plan.brand), ("年费", offer.annual), ("配置", offer.configuration),
            ("剩余库存", offer.stock), ("直达链接", plan.url),
        )
        html.append('<table style="width:100%;border-collapse:collapse;background:#fff;'
                    'border:1px solid #cad5e3;margin:0 0 16px"><tbody>')
        html.append('<tr><th colspan="2" scope="colgroup" style="text-align:left;padding:12px;'
                    f'background:#162e58;color:#fff">{escape(plan.name)}</th></tr>')
        plain.extend(("", plan.name))
        for label, value in rows:
            rendered = escape(value)
            if label == "直达链接":
                rendered = (f'<a href="{escape(plan.url)}" style="display:inline-block;background:#1c52a0;'
                            'color:#fff;text-decoration:none;padding:7px 12px;border-radius:4px">官网订购</a>')
            html.append('<tr><th scope="row" style="width:6em;text-align:left;vertical-align:top;'
                        f'padding:8px;background:#eef3fb;border-top:1px solid #dee6ef">{label}</th>'
                        f'<td style="padding:8px;border-top:1px solid #dee6ef">{rendered}</td></tr>')
            plain.append(f"{label}　{value}")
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


def load_inventory():
    if not STATE_PATH.exists():
        return {}
    raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    if raw.get("version") == 3:
        inventory = raw["inventory"].get("搬瓦工 洛杉矶 DC1", {})
    elif raw.get("version") == 4:
        inventory = raw["inventory"]
    else:
        raise ValueError("stock_state.json 版本错误")
    if not isinstance(inventory, dict) or any(type(x) is not bool for x in inventory.values()):
        raise ValueError("库存状态错误")
    return {p.pid: inventory[p.pid] for p in sources.PLANS if p.pid in inventory}


def save_inventory(inventory):
    state = {"version": 4, "inventory": inventory}
    data = json.dumps(state, indent=2, sort_keys=True) + "\n"
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(data, encoding="utf-8", newline="\n")
    tmp.replace(STATE_PATH)


def quiet_now():
    enabled = os.getenv("QUIET_HOURS_ENABLED", "").strip().lower() in {"true", "1", "yes", "on"}
    now = datetime.now(BEIJING)
    return enabled and (now.hour, now.minute) < (8, 30)


def run_check(dry_run=False):
    inventory = load_inventory()
    alerts = []
    # An unknown response is never evidence that a previously available plan sold out.
    with ThreadPoolExecutor(max_workers=4) as pool:
        for plan, result in zip(sources.PLANS, pool.map(check_order, sources.PLANS)):
            logging.info("%s %s [%s] %s", plan.brand, plan.name, plan.pid, result.reason)
            if result.available is False:
                inventory[plan.pid] = False
            elif result.available and not inventory.get(plan.pid) and not quiet_now():
                confirm = check_order(plan)
                logging.info("%s 二次核验 %s", plan.name, confirm.reason)
                if confirm.available and confirm.offer:
                    alerts.append(confirm.offer)
                elif confirm.available is False:
                    inventory[plan.pid] = False

    if dry_run:
        logging.info("只读核验，候选 %d 条，未发信或写入状态。", len(alerts))
        return 0
    # Recheck time at delivery. Leave quiet-hour candidates unacknowledged for a fresh poll.
    if alerts and not quiet_now():
        try:
            send_email(alerts)
        except (MailDeliveryError, RuntimeError):
            save_inventory(inventory)
            raise
        inventory.update({offer.plan.pid: True for offer in alerts})
        logging.info("已发送 %d 条提醒。", len(alerts))
    else:
        logging.info("静音时段，等待重新核验。" if quiet_now() else "无新增可下单套餐。")
    save_inventory(inventory)
    return 0


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--test-mail", action="store_true", help="手动发送模拟邮件")
    mode.add_argument("--dry-run", action="store_true", help="只读核验，不发送邮件、不写入状态")
    args = parser.parse_args()
    try:
        if args.dry_run:
            return run_check(dry_run=True)
        required_mailbox()
        if args.test_mail:
            send_email([test_offer()], test=True)
            return 0
        return run_check()
    except (MailDeliveryError, RuntimeError) as exc:
        logging.error("%s", exc)
    except Exception as exc:
        logging.error("巡检失败 %s", type(exc).__name__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
