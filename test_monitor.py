import json
import os
from pathlib import Path
import smtplib
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

from bs4 import BeautifulSoup

import monitor
import sources


PLANS = {p.pid: p for p in sources.PLANS}
BWH, DMIT = PLANS["157"], PLANS["186"]
AGGREGATE = """MEGABOX-PRO 补货 99 台
<a href="https://stock.hostmonit.com/bwh">抢购</a>
<a href="https://dash.lazycat.wiki/bwh">99 Available</a> https://t.me/hostmonit/99"""


def cart(plan, *, price="$49.90 USD Annually", stock="3 Available"):
    return f"""<form action="/cart.php?a=confproduct&amp;i=0" method="post">
      <div class="cartbox"><strong>VPS - {plan.name}</strong></div>
      <input name="pid" type="hidden" value="{plan.pid}">
      2 vCPU 1 GB RAM 2 TB Transfer 2 Gbps {stock}
      <select name="billingcycle"><option value="annually">{price}</option></select>
      <input type="submit" value="Add to Cart"></form>"""


def response(html="", status=200, **headers):
    return SimpleNamespace(content=html.encode(), status_code=status, headers=headers)


class CartTests(unittest.TestCase):
    def test_catalog_and_models(self):
        self.assertEqual(set(PLANS), {"129", "131", "144", "147", "151", "153", "156",
                                     "157", "183", "186", "188", "218"})
        for p in PLANS.values():
            with self.subTest(pid=p.pid):
                self.assertTrue(sources.parse_order(p, p.url, cart(p)).available)
        self.assertTrue(sources.matches_name(PLANS["151"], "VPS - Self-managed - MINIBOX-10-512"))
        self.assertTrue(sources.matches_name(DMIT, "PVM.LAX.AS3.Pro.MALIBU"))
        self.assertFalse(sources.matches_name(DMIT, "LAX.Pro.TINY"))

    def test_link_whitelist(self):
        for host in ("stock.hostmonit.com", "dash.lazycat.wiki", "t.me", "bwh81.net.example.org",
                     "bwh81.net@localhost", "evil@bwh81.net", "dmit.io", "bwh81.net:9443"):
            self.assertFalse(sources.official_cart(BWH, BWH.url.replace("bwh81.net", host)))
        for url in (BWH.url + "&pid=157", BWH.url + "#foo", BWH.url + "&redirect=bad",
                    BWH.url.replace("https:", "http:"), BWH.url.replace("157", "156"),
                    BWH.url.replace("cart", "aff"), BWH.url.replace("add", "view")):
            self.assertFalse(sources.official_cart(BWH, url))
        for host in ("bandwagonhost.com", "bwh81.net", "bwh88.net", "bwh89.net"):
            self.assertTrue(sources.official_cart(BWH, BWH.url.replace("bwh81.net", host)))
        self.assertFalse(sources.official_cart(DMIT, DMIT.url.replace("dmit.io", "shop.dmit.io")))

    @patch.object(monitor.requests, "Session")
    def test_redirect_checked_before_request(self, session):
        get = session.return_value.__enter__.return_value.get
        get.return_value = response(status=302, Location="https://dash.lazycat.wiki/cart.php?a=confproduct")
        self.assertIsNone(monitor.check_order(BWH).available)
        self.assertEqual(get.call_count, 1)
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        get.side_effect = [response(status=302, Location="/cart.php?a=confproduct&i=0"), response(cart(BWH))]
        self.assertTrue(monitor.check_order(BWH).available)

    def test_missing_or_unsafe_order_evidence(self):
        html = cart(BWH)
        for page in ("Shopping Cart", AGGREGATE, html.replace("MEGABOX-PRO", "REGULAR"),
                     html.replace('value="157"', 'value="123"'), html.replace("Add to Cart", "Login"),
                     html.replace('type="submit"', 'type="submit" disabled'),
                     html.replace('type="submit"', 'type="submit" aria-disabled="true"'),
                     html.replace('type="submit"', 'type="submit" style="display: none"'),
                     html.replace("/cart.php", "https://evil.invalid/cart.php"),
                     html + "Invite code required", html + "Just a moment...", html + "维护中",
                     html + '<div id="cf-wrapper">Out Of Stock</div>'):
            with self.subTest(page=page[:60]):
                self.assertIsNone(sources.parse_order(BWH, BWH.url, page).available)
        for marker in ("Out of Stock", "Sold out", "缺货", "已售罄", "0 可用", "0 Available", "库存：0"):
            self.assertIs(sources.parse_order(BWH, BWH.url, html + marker).available, False, marker)

    def test_budgets_and_cycle(self):
        for p, price, ok in ((BWH, "$110/年", True), (BWH, "$111/年", False),
                             (PLANS["131"], "$120/年", True), (PLANS["131"], "$121/年", False),
                             (DMIT, "¥800/年", True), (DMIT, "¥801/年", False),
                             (DMIT, "$110/年", True), (DMIT, "$111/年", False),
                             (DMIT, "$11.99/month", False), (DMIT, "€100/year", True)):
            self.assertEqual(sources.within_budget(price, p, lambda: Decimal("1.10")), ok)
        self.assertIsNone(sources.parse_order(DMIT, DMIT.url, cart(DMIT, price="$111/year")).available)
        monthly = cart(DMIT, price="$4/month").replace("annually", "monthly")
        self.assertIsNone(sources.parse_order(DMIT, DMIT.url, monthly).available)
        result = sources.parse_order(BWH, BWH.url, cart(BWH, price="", stock="99"))
        self.assertEqual(result.offer.annual, "以官网下单页为准")
        self.assertNotIn("99", result.offer.stock)


class PollTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(temp) / "stock_state.json"
        self.enterContext(patch.object(monitor, "STATE_PATH", self.path))
        self.enterContext(patch.object(sources, "PLANS", (BWH, DMIT)))
        self.enterContext(patch.dict(os.environ, {"QUIET_HOURS_ENABLED": "false"}))
        self.mail = self.enterContext(patch.object(monitor, "send_email"))
        session = self.enterContext(patch.object(monitor.requests, "Session"))
        self.pages = {p.url: response(cart(p)) for p in sources.PLANS}
        self.get = session.return_value.__enter__.return_value.get
        self.get.side_effect = lambda url, **_: self.pages[url]

    def test_aggregate_incident_no_email(self):
        self.pages = {p.url: response(AGGREGATE) for p in sources.PLANS}
        self.assertEqual(monitor.run_check(), 0)
        self.mail.assert_not_called()
        self.assertEqual({call.args[0] for call in self.get.call_args_list}, set(self.pages))

    def test_inaccessible_or_sold_out_on_first_observation(self):
        for r in (response("Out of Stock"), response(cart(BWH), 403),
                  response(cart(BWH) + "Cloudflare challenge"), response("Shopping Cart")):
            self.pages = {p.url: r for p in sources.PLANS}
            self.assertEqual(monitor.run_check(), 0)
        self.get.side_effect = TimeoutError("timeout")
        self.assertEqual(monitor.run_check(), 0)
        self.mail.assert_not_called()

    def test_one_blocked_vendor_does_not_suppress_other(self):
        self.pages[DMIT.url] = response(status=403)
        monitor.run_check()
        self.assertEqual([o.plan for o in self.mail.call_args.args[0]], [BWH])
        self.assertEqual(monitor.load_inventory(), {"157": True})

    def test_midnight_during_confirmation(self):
        with patch.object(monitor, "quiet_now", side_effect=[False, False, True, True]):
            monitor.run_check()
        self.mail.assert_not_called()
        self.assertEqual(monitor.load_inventory(), {})

    def test_official_double_confirmation_and_digest(self):
        self.pages[BWH.url] = response(cart(BWH) + AGGREGATE)
        self.assertEqual(monitor.run_check(), 0)
        self.assertEqual(self.get.call_count, 4)
        self.mail.assert_called_once()
        offers = self.mail.call_args.args[0]
        html, plain = monitor.format_email(offers)
        doc = BeautifulSoup(html, "html.parser")
        self.assertEqual([a["href"] for a in doc.select("a")], [BWH.url, DMIT.url])
        self.assertEqual([x.text for x in doc.select('th[scope="row"]')],
                         ["品牌", "年费", "配置", "剩余库存", "直达链接"] * 2)
        for bad in ("hostmonit", "lazycat", "t.me/", "99 台", "优惠码", "折后", "BWH" + "CGLUKKB"):
            self.assertNotIn(bad, html + plain)
        self.assertIn("$49.90/年", plain)
        self.assertIn("3 台", plain)
        self.assertEqual(monitor.run_check(), 0)
        self.mail.assert_called_once()

    def test_unknown_preserves_state_and_sold_out_rearms(self):
        monitor.run_check()
        self.mail.reset_mock()
        self.pages = {p.url: response(cart(p), 403) for p in sources.PLANS}
        self.assertEqual(monitor.run_check(), 0)
        default_get = self.get.side_effect
        self.get.side_effect = TimeoutError("timeout")
        self.assertEqual(monitor.run_check(), 0)
        self.get.side_effect = default_get
        self.assertEqual(monitor.load_inventory(), {"157": True, "186": True})
        self.pages = {p.url: response(cart(p)) for p in sources.PLANS}
        monitor.run_check()
        self.pages[DMIT.url] = response("Out of Stock")
        monitor.run_check()
        self.mail.assert_not_called()
        self.pages[DMIT.url] = response(cart(DMIT))
        monitor.run_check()
        self.assertEqual([o.plan for o in self.mail.call_args.args[0]], [DMIT])

    def test_confirmation_failure_silent(self):
        seen = set()
        def get(url, **kwargs):
            if url in seen:
                return response(status=403)
            seen.add(url)
            return self.pages[url]
        self.get.side_effect = get
        monitor.run_check()
        self.mail.assert_not_called()
        self.assertEqual(monitor.load_inventory(), {})

    def test_quiet_hours_expire_and_revalidate(self):
        with patch.dict(os.environ, {"QUIET_HOURS_ENABLED": "true"}), patch.object(monitor, "datetime") as clock:
            for hour, minute in [(0, 0), (8, 29)]:
                clock.now.return_value = datetime(2026, 1, 1, hour, minute)
                monitor.run_check()
                self.mail.assert_not_called()
                clock.now.assert_called_with(monitor.BEIJING)
            self.pages[DMIT.url] = response("Out of Stock")
            clock.now.return_value = datetime(2026, 1, 1, 8, 30)
            monitor.run_check()
            self.assertEqual([o.plan for o in self.mail.call_args.args[0]], [BWH])

    def test_dry_run(self):
        self.assertEqual(monitor.run_check(True), 0)
        self.mail.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_migration_and_failed_delivery_retry(self):
        self.path.write_text(json.dumps({"version": 3, "inventory": {"搬瓦工 洛杉矶 DC1": {"157": True}},
                                        "telegram": {"old": 99}}), encoding="utf8")
        self.mail.side_effect = monitor.MailDeliveryError("SMTPError")
        with self.assertRaises(monitor.MailDeliveryError):
            monitor.run_check()
        self.assertEqual(monitor.load_inventory(), {"157": True})
        self.mail.side_effect = None
        monitor.run_check()
        self.assertEqual([o.plan for o in self.mail.call_args.args[0]], [DMIT])
        self.assertNotIn("telegram", self.path.read_text())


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
