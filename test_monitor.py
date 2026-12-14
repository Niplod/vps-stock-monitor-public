import json
import os
from pathlib import Path
import smtplib
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode

import monitor
import sources


CLOUDSILK_STOCK_PAGE = "https://stock.pickmyvps.com/store/cloudsilk?" + urlencode({
    "region": "san-jose",
    "group": "美国圣何塞-大陆优化bgp",
})
CLOUDSILK_PLAN_NAME = "美国-大陆优化BGP-套餐B"
CLOUDSILK_ORDER_URL = sources.CLOUDSILK_URL + "/mei-guo-tao-can-b"


def response(status=200, body=""):
    result = monitor.requests.Response()
    result.status_code = status
    result.ok = status == 200
    result.content = body.encode()
    return result


class TelegramTests(unittest.TestCase):
    def test_dmit_budgets_keywords_and_direct_link(self):
        links = ["https://www.dmit.io/", "https://www.dmit.io/cart.php?a=add&pid=300"]
        for channel in ("dmitnews", "hostmonit"):
            for deal in ("AS3 FONTANA $110/year", "palmSPRING ¥800/年", "Palm Spring $100/year",
                         "LAX.AS3.EB CORONA $100/year", "MALIBU $100/year"):
                with self.subTest(channel=channel, deal=deal):
                    offer, = sources.telegram_alerts(channel, 8, f"DMIT {deal} · 2TB transfer", links)
                    self.assertEqual((offer.brand, offer.url), ("DMIT", links[1]))
            for deal in ("FONTANA $110.01/year", "Palm Spring ¥801/年"):
                with self.subTest(channel=channel, deal=deal):
                    self.assertFalse(sources.telegram_alerts(channel, 8, f"DMIT {deal}", links))

    def test_dmit_exclusions_apply_to_both_channels(self):
        for channel in ("dmitnews", "hostmonit"):
            for excluded in ("LAX.Pro.TINY", "LAX.EB.TINY", "LAX.Pro.WEE", "LAX.AS3.Pro.WEE",
                             "T1", "HKG", "TYO", "AN5", "sPro", "STARTER", "MINI", "MICRO"):
                with self.subTest(channel=channel, excluded=excluded):
                    body = f"DMIT AS3 FONTANA {excluded} $90/year"
                    self.assertFalse(sources.telegram_alerts(channel, 8, body, []))


class CheckTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.state_file = Path(directory, "stock_state.json")
        self.enterContext(patch.object(monitor, "STATE_PATH", self.state_file))
        self.mail = self.enterContext(patch.object(monitor, "send_email"))
        self.web = {
            sources.ZGO_SPECIAL: "No products available",
            sources.SPARTAN_URL: self.whmcs_card("Seattle entry", "$6/month"),
            sources.CLOUDSILK_URL: self.whmcs_card("套餐 B", "¥299/年"),
        }
        for pid in sources.BWH_PLANS:
            self.web[sources.bwh_offer(pid).url] = "<h1>Shopping Cart</h1>Out of Stock"
        self.channels = {
            f"https://t.me/s/{name}": f'<div data-post="{name}/8"></div>'
            for name in ("dmitnews", "hostmonit", "v_ps_channel")
        }
        self.pages = self.web | self.channels
        self.blocked = {}
        self.get = self.enterContext(patch.object(monitor.requests, "get", side_effect=self.get_response))

    @staticmethod
    def whmcs_card(name, price):
        return (f'<div id="products"><div class="product" id="product2"><header><span>{name}</span></header>'
                f'<div class="product-pricing">{price}</div><div class="qty">0 Available</div></div></div>')

    def get_response(self, url, **kwargs):
        return response(self.blocked[url]) if url in self.blocked else response(body=self.pages[url])

    def state(self):
        return json.loads(self.state_file.read_bytes())

    def test_merchant_403_preserves_its_state_and_refreshes_other_sources(self):
        self.blocked[sources.ZGO_SPECIAL] = 403
        old_catalog = {"88": {"name": "Los Angeles Promo", "price": "$49/yr",
                              "url": sources.ZGO_SPECIAL + "&id=88", "available": True, "eligible": True}}
        self.state_file.write_text(json.dumps({
            "version": 3, "inventory": {sources.ZGO_SPECIAL_KEY: {"88": True}, "DMIT 洛杉矶官网": {}},
            "catalogs": {sources.ZGO_SPECIAL_KEY: old_catalog, "DMIT 洛杉矶官网": {}},
            "telegram": dict.fromkeys(sources.CHANNELS, 7),
        }), encoding="utf-8")
        with self.assertLogs(level="WARNING") as logs:
            self.assertEqual(monitor.run_check(), 0)
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(logs.records[0].levelname, "WARNING")
        self.assertIn("ZgoCloud Special Offer", logs.output[0])
        self.assertIn("403", logs.output[0])
        self.assertCountEqual([call.args[0] for call in self.get.call_args_list], self.pages)
        state = self.state()
        self.assertEqual(state["inventory"][sources.ZGO_SPECIAL_KEY], {"88": True})
        self.assertEqual(state["catalogs"][sources.ZGO_SPECIAL_KEY], old_catalog)
        self.assertIn(sources.CLOUDSILK_KEY, state["catalogs"])
        self.assertNotIn("DMIT 洛杉矶官网", state["inventory"])
        self.assertNotIn("DMIT 洛杉矶官网", state["catalogs"])
        self.assertEqual(state["telegram"], {"dmitnews": 8, "hostmonit": 8, "v_ps_channel": 8})
        self.mail.assert_not_called()

    def test_other_merchant_errors_also_allow_partial_success(self):
        self.blocked[sources.CLOUDSILK_URL] = 500
        with self.assertLogs(level="WARNING") as logs:
            self.assertEqual(monitor.run_check(), 0)
        self.assertIn("HTTP Error 500", logs.output[0])
        self.assertEqual(self.state()["telegram"]["hostmonit"], 8)

    def seed_cloudsilk(self):
        entries = {
            "2": {"name": CLOUDSILK_PLAN_NAME, "price": "￥299.99CNY 每年", "url": CLOUDSILK_ORDER_URL,
                  "available": False, "eligible": True},
            "3": {"name": "套餐C", "price": "￥549.99CNY 每年", "url": sources.CLOUDSILK_URL + "/plan-c",
                  "available": True, "eligible": False},
        }
        self.state_file.write_text(json.dumps({
            "version": 3, "inventory": {sources.CLOUDSILK_KEY: {"2": False}},
            "catalogs": {sources.CLOUDSILK_KEY: entries}, "telegram": dict.fromkeys(sources.CHANNELS, 7),
        }), encoding="utf-8")
        return entries

    @staticmethod
    def backup_cloudsilk(age="1 分钟前", price="¥299.99", status="有货", route="4837"):
        query = CLOUDSILK_STOCK_PAGE.partition("?")[2].replace("&", "&amp;")
        return (
            f'<span class="detection is-ok"><span class="detection-when">最后检测 {age}</span></span>'
            f'<section id="plans"><a class="plan-card" href="/store/cloudsilk?{query}">'
            f'<span class="plan-card-title">{CLOUDSILK_PLAN_NAME}</span>'
            f'<span class="tag is-line">{route}</span><span class="price-main">{price} / 年付</span>'
            f'<span class="stock">{status}</span></a></section>'
        )

    def test_cloudsilk_403_restocks_from_fresh_4837_backup_once(self):
        entries = self.seed_cloudsilk()
        self.blocked[sources.CLOUDSILK_URL] = 403
        self.pages[CLOUDSILK_STOCK_PAGE] = self.backup_cloudsilk()
        self.assertEqual(monitor.run_check(), 0)
        self.mail.assert_called_once()
        offer, = self.mail.call_args.args[0]
        self.assertEqual(offer.name, CLOUDSILK_PLAN_NAME)
        self.assertEqual(offer.url, CLOUDSILK_ORDER_URL)
        self.assertIn("PickMyVPS", offer.stock)
        state = self.state()
        self.assertTrue(state["inventory"][sources.CLOUDSILK_KEY]["2"])
        self.assertEqual(state["catalogs"][sources.CLOUDSILK_KEY]["3"], entries["3"])
        self.assertEqual(monitor.run_check(), 0)
        self.mail.assert_called_once()

    def test_cloudsilk_rejects_stale_or_wrong_backup(self):
        entries = self.seed_cloudsilk()
        self.blocked[sources.CLOUDSILK_URL] = 403
        for page in (self.backup_cloudsilk(age="21 分钟前"), self.backup_cloudsilk(route="9929"),
                     self.backup_cloudsilk(price="价格未知"), self.backup_cloudsilk(status="检测中")):
            self.get.reset_mock()
            self.pages[CLOUDSILK_STOCK_PAGE] = page
            with self.assertLogs(level="WARNING"):
                self.assertEqual(monitor.run_check(), 0)
            self.assertIn(CLOUDSILK_STOCK_PAGE, [call.args[0] for call in self.get.call_args_list])
            self.assertEqual(self.state()["catalogs"][sources.CLOUDSILK_KEY], entries)
            self.mail.assert_not_called()

    def test_cloudsilk_fresh_sold_out_updates_snapshot_without_alert(self):
        self.seed_cloudsilk()
        self.blocked[sources.CLOUDSILK_URL] = 403
        self.pages[CLOUDSILK_STOCK_PAGE] = self.backup_cloudsilk(age="刚刚", status="售罄")
        self.assertEqual(monitor.run_check(), 0)
        self.assertEqual(self.state()["catalogs"][sources.CLOUDSILK_KEY]["2"]["price"], "¥299.99 / 年付")
        self.assertFalse(self.state()["inventory"][sources.CLOUDSILK_KEY]["2"])
        self.mail.assert_not_called()

    def test_telegram_failure_remains_fatal_and_preserves_partial_progress(self):
        self.blocked["https://t.me/s/dmitnews"] = 403
        with self.assertLogs(level="ERROR") as logs:
            self.assertEqual(monitor.run_check(), 1)
        self.assertIn("Telegram dmitnews", logs.output[0])
        self.assertEqual(self.state()["telegram"], {"hostmonit": 8, "v_ps_channel": 8})
        self.assertIn(sources.CLOUDSILK_KEY, self.state()["catalogs"])

    def test_all_sources_failing_returns_nonzero_and_preserves_file(self):
        self.blocked = dict.fromkeys(self.pages, 403)
        original = json.dumps({
            "version": 3, "inventory": {sources.ZGO_SPECIAL_KEY: {"88": True}},
            "catalogs": {}, "telegram": dict.fromkeys(sources.CHANNELS, 7),
        })
        self.state_file.write_text(original, encoding="utf-8")
        with self.assertLogs(level="ERROR") as logs:
            self.assertEqual(monitor.run_check(), 1)
        self.assertTrue(any("全部监控源" in line for line in logs.output))
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), original)
        self.mail.assert_not_called()


class MailTests(unittest.TestCase):
    def setUp(self):
        self.address = "private-recipient@example.invalid"
        self.password = "synthetic-smtp-credential"
        self.enterContext(patch.dict(os.environ, {"MAILBOX": self.address, "SMTP_PASS": self.password}))
        self.enterContext(patch("sys.argv", ["monitor.py", "--test-mail"]))
        self.server = MagicMock()
        self.smtp = self.enterContext(patch.object(monitor.smtplib, "SMTP_SSL", return_value=self.server))
        self.connection = self.server.__enter__.return_value

    def test_missing_mailbox_stops_before_polling_or_sending(self):
        with patch.dict(os.environ, {"MAILBOX": " "}), patch("sys.argv", ["monitor.py"]), \
                patch.object(monitor, "run_check") as poll, self.assertLogs(level="ERROR") as logs:
            self.assertEqual(monitor.main(), 1)
        self.assertIn("MAILBOX", logs.output[0])
        poll.assert_not_called()
        self.smtp.assert_not_called()

    def test_uses_configured_mailbox_for_login_and_message(self):
        self.assertEqual(monitor.main(), 0)
        self.connection.login.assert_called_once_with(self.address, self.password)
        message = self.connection.send_message.call_args.args[0]
        self.assertEqual((str(message["From"]), str(message["To"])), (self.address, self.address))

    def test_recipients_refused_logs_only_type_and_code(self):
        detail = f"rejected {self.address} password {self.password}".encode()
        self.connection.send_message.side_effect = smtplib.SMTPRecipientsRefused({self.address: (550, detail)})
        with self.assertLogs(level="ERROR") as logs:
            self.assertEqual(monitor.main(), 1)
        self.assertEqual(logs.output, ["ERROR:root:SMTPRecipientsRefused (code=550)"])

    def test_smtp_response_and_socket_failures_are_sanitized(self):
        detail = f"{self.address} {self.password}"
        for exc, expected in (
            (smtplib.SMTPResponseException(535, detail.encode()), "SMTPResponseException (code=535)"),
            (OSError(detail), "OSError"),
        ):
            with self.subTest(expected=expected):
                self.connection.login.side_effect = exc
                with self.assertLogs(level="ERROR") as logs:
                    self.assertEqual(monitor.main(), 1)
                self.assertEqual(logs.output, [f"ERROR:root:{expected}"])


if __name__ == "__main__":
    unittest.main()
