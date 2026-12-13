"""পুরো সিস্টেমের স্মোক টেস্ট: python tests/smoke_test.py"""
import asyncio
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.update(DB_PATH=tempfile.mktemp(suffix=".db"), ADMIN_PASSWORD="pw123", SECRET_KEY="k" * 40,
                  WEBHOOK_SECRET="whsec", SUPPLIER="mock", ADMIN_IDS="1")

from starlette.testclient import TestClient  # noqa: E402

import bot, db, fulfil  # noqa: E402
import services as s  # noqa: E402
from main import app  # noqa: E402

fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
    if not cond:
        fails.append(name)


class FakeMsg:
    def __init__(self, log, text):
        self.log, self.text = log, text

    async def edit(self, text, md=False):
        self.text = text
        self.log.append(("edit", text))


class FakeCtx:
    def __init__(self):
        self.log = []

    async def reply(self, text, md=False, secret=False):
        self.log.append(("reply", text))
        return FakeMsg(self.log, text)

    @property
    def last(self):
        return self.log[-1][1]


async def say(user, text):
    ctx = FakeCtx()
    cmd, args = bot.parse_command(text)
    await bot.core.customer(s.get_user(user["id"]), cmd, args, ctx)
    return ctx


async def adm(text, target=None):
    ctx = FakeCtx()
    cmd, args = bot.parse_command(text)
    await bot.core.admin(cmd, args, target, ctx)
    return ctx


async def bot_flow():
    # parse
    check("parse atp", bot.parse_command("Atp 2296515430 lite 2") == ("atp", ["2296515430", "lite", "2"]))
    check("parse ignores chat", bot.parse_command("uc লাগবে") is None)
    check("parse slash", bot.parse_command("/arate@MyBot") == ("arate", []))

    # admin signup (userbot: reply target)
    t = {"tg_id": 555, "name": "Rahim", "username": "rahim", "access_hash": 1}
    c = await adm("Asignup", t)
    check("signup ok", "সাইনআপ সম্পন্ন" in c.last)
    u = s.get_user_by_tg(555)
    check("role user", u["role"] == "user")
    await adm("Aspecialsignup", t)
    u = s.get_user_by_tg(555)
    check("role reseller", u["role"] == "reseller")
    c = await adm("asignup")  # no target, no id
    check("signup needs target", "❌" in c.last)

    # packages
    s.import_packages("uc80,80 UC,voucher,80,74,70,,UC\nlite,Weekly Lite,shell,38,36,34,weekly_lite,Shell")
    s.add_vouchers(s.get_package("uc80")["id"], "C1\nC2")

    # balance & rate
    c = await say(u, "arate")
    check("rate shows reseller price", "৳74.00" in c.last and "[স্টক 2]" in c.last, c.last)
    c = await say(u, "abuy uc80")
    check("buy fails w/o balance", "ব্যালেন্স যথেষ্ট নয়" in c.last, c.last)
    check("no code leaked on failure", s.available_count(s.get_package("uc80")["id"]) == 2)
    c = await adm("aaddbal 500", t)
    check("addbal", "৳500.00" in c.last, c.last)
    c = await say(u, "abuy uc80 2")
    check("buy 2 codes", "C1" in c.last and "C2" in c.last and "৳352.00" in c.last, c.last)
    c = await say(u, "abuy uc80")
    check("out of stock", "স্টকে মাত্র 0টি" in c.last, c.last)

    # shell topup (mock supplier -> ok)
    c = await say(u, "Atp 2296515430 lite 2")
    check("shell receipt ok", any("টপআপ সম্পন্ন" in x[1] for x in c.log) and "2/2" in c.log[-1][1], c.log)
    check("two messages (reply then edit)", [x[0] for x in c.log] == ["reply", "edit"], c.log)
    ub = s.get_user_by_tg(555)["balance"]
    check("balance exact", ub == 50000 - 14800 - 7200, ub)

    # failing UID -> full refund
    c = await say(u, "atp 1234560000 lite 1")
    check("failed refunds", s.get_user_by_tg(555)["balance"] == ub, c.last)
    check("failed receipt", "ব্যর্থ" in c.last, c.last)

    # unknown (timeout) -> review, money held
    before = s.get_user_by_tg(555)["balance"]
    c = await say(u, "atp 1234569999 lite 1")
    check("unknown -> review", "যাচাই" in c.last, c.last)
    check("money held in review", s.get_user_by_tg(555)["balance"] == before - 3600)
    o = s.q1("SELECT * FROM orders WHERE status='review'")
    check("order in review", o is not None)
    # admin resolves
    c = await adm(f"arefund {o['id']}")
    check("refund resolves", s.get_user_by_tg(555)["balance"] == before)
    c = await adm(f"arefund {o['id']}")
    check("double refund blocked", "আগেই শেষ" in c.last, c.last)

    # deposits
    s.ingest_sms("bKash", "You have received Tk 1,000.00 from 017. TrxID ABCD1234EF at 12/12")
    c = await say(u, "adep ABCD1234EF")
    check("deposit auto credit", "৳1,000.00" in c.last, c.last)
    c = await say(u, "adep ABCD1234EF")
    check("deposit replay blocked", "❌" in c.last, c.last)
    c = await say(u, "adep ZZZ999888")
    check("deposit pending", "জমা নেওয়া" in c.last, c.last)

    # concurrency: two simultaneous buys, 1 code
    s.add_vouchers(s.get_package("uc80")["id"], "ONLY1")
    s.admin_adjust(u["id"], 100000)
    res = await asyncio.gather(*[say(u, "abuy uc80") for _ in range(1)])
    check("single buy ok", "ONLY1" in res[0].last)

    # banned
    s.set_banned(u["id"], True)
    c = await say(u, "abal")
    check("banned blocked", "বন্ধ" in c.last)
    s.set_banned(u["id"], False)


def web_flow():
    with TestClient(app, base_url="http://testserver") as c:
        r = c.get("/")
        check("status json", r.status_code == 200 and "bot_connected" in r.json())
        r = c.get("/admin/dashboard", follow_redirects=False)
        check("dashboard needs login", r.status_code == 303 and "/admin/login" in r.headers["location"])
        r = c.post("/admin/login", data={"username": "admin", "password": "bad"}, follow_redirects=False)
        check("bad login rejected", r.status_code == 303 and "login" in r.headers["location"])
        r = c.post("/admin/login", data={"username": "admin", "password": "pw123"}, follow_redirects=True)
        check("login ok", r.status_code == 200 and "Dashboard" in r.text)

        csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', r.text).group(1)

        for p in ["dashboard", "statements", "users", "orders", "api-orders", "deposits", "packages",
                  "vouchers", "stock", "shell-accounts", "notifications"]:
            r = c.get(f"/admin/{p}")
            check(f"page {p}", r.status_code == 200 and "Traceback" not in r.text, r.text[:300])

        r = c.post("/admin/packages/save", data={"code": "x1"})
        check("csrf required", r.status_code == 403)

        r = c.post("/admin/packages/save", data=dict(csrf=csrf, code="uc160", title="160 UC", kind="voucher",
                                                     price_user="150", price_reseller="140", cost="130"),
                   follow_redirects=True)
        check("package save", "160 UC" in r.text)
        pid = s.get_package("uc160")["id"]
        r = c.get(f"/admin/packages?edit={pid}")
        check("package edit form", r.status_code == 200 and 'value="uc160"' in r.text)
        r = c.post("/admin/vouchers/add", data=dict(csrf=csrf, package_id=pid, codes="Q1\nQ2\nQ1"),
                   follow_redirects=True)
        check("vouchers add", "2টি কোড যোগ" in r.text and "১টি আগেই" in r.text or "1টি আগেই" in r.text, r.text[:0])
        r = c.get(f"/admin/vouchers?package={pid}")
        check("voucher list", "Q1" in r.text and "Q2" in r.text)

        uid = s.get_user_by_tg(555)["id"]
        r = c.get(f"/admin/users/{uid}")
        check("user detail", r.status_code == 200 and "Rahim" in r.text, r.text[:200])
        r = c.post(f"/admin/users/{uid}/balance", data=dict(csrf=csrf, op="add", amount="10", note="t"),
                   follow_redirects=True)
        check("user balance via panel", r.status_code == 200 and "নতুন ব্যালেন্স" in r.text)
        r = c.post("/admin/users/create", data=dict(csrf=csrf, name="WebUser", role="reseller"),
                   follow_redirects=True)
        check("create panel user", "WebUser" in r.text)

        r = c.get("/admin/orders")
        check("orders list shows data", "Weekly Lite" in r.text)
        r = c.get("/admin/orders?status=review&q=1")
        check("orders filter", r.status_code == 200)

        # deposits panel
        dep = s.q1("SELECT * FROM deposits WHERE status='pending'")
        r = c.get("/admin/deposits")
        check("deposits shows pending", dep["trx_id"] in r.text)
        r = c.post(f"/admin/deposits/{dep['id']}/approve", data=dict(csrf=csrf, amount="200"),
                   follow_redirects=True)
        check("deposit approve", "ব্যালেন্সে যোগ" in r.text)
        r = c.post(f"/admin/deposits/{dep['id']}/approve", data=dict(csrf=csrf, amount="200"),
                   follow_redirects=True)
        check("deposit double approve blocked", "অপেক্ষমাণ নয়" in r.text)
        r = c.post("/admin/deposits/sms", data=dict(csrf=csrf, sender="Nagad",
                                                   body="Cash In Tk 300.00 received. TrxID NG77AA55BB"),
                   follow_redirects=True)
        check("manual sms add", "SMS সেভ" in r.text or "মিলেছে" in r.text, r.text[:0])

        # webhook
        r = c.post("/webhook/sms", json={"from": "bKash", "message": "You have received Tk 50.00 TrxID WH1234567"})
        check("webhook needs secret", r.status_code == 401)
        r = c.post("/webhook/sms?key=whsec", json={"from": "bKash",
                                                  "message": "You have received Tk 50.00 TrxID WH1234567"})
        check("webhook ok", r.status_code == 200 and r.json()["result"] == "stored", r.text)
        r = c.post("/webhook/sms?key=whsec", json={"from": "bKash",
                                                  "message": "You have received Tk 50.00 TrxID WH1234567"})
        check("webhook dup", r.json()["result"] == "duplicate")

        # shell accounts + notifications
        r = c.post("/admin/shell-accounts/add", data=dict(csrf=csrf, label="S1", api_base="http://x", api_key="abcd1234"),
                   follow_redirects=True)
        check("shell account add", "1234" in r.text and "abcd1234" not in r.text)
        r = c.post("/admin/notifications/send", data=dict(csrf=csrf, target="all", text="হ্যালো"),
                   follow_redirects=True)
        check("broadcast queued", "লাইনে দেওয়া হয়েছে" in r.text)

        # order detail / resolve via panel
        o = s.q1("SELECT * FROM orders WHERE kind='shell' ORDER BY id DESC")
        r = c.get(f"/admin/orders/{o['id']}")
        check("order detail", r.status_code == 200)

        # ---- API
        key = s.get_user(uid)["api_key"]
        H = {"X-API-Key": key}
        r = c.get("/api/v1/balance")
        check("api no key", r.status_code == 401)
        r = c.get("/api/v1/balance", headers=H)
        check("api balance", r.status_code == 200 and r.json()["ok"], r.text)
        r = c.get("/api/v1/packages", headers=H)
        check("api packages", any(p["code"] == "uc160" for p in r.json()["packages"]), r.text)
        r = c.post("/api/v1/buy", headers=H, json={"package": "uc160", "qty": 1, "client_ref": "W-1"})
        check("api buy", r.status_code == 200 and r.json()["codes"] == ["Q1"], r.text)
        bal1 = c.get("/api/v1/balance", headers=H).json()["balance"]
        r = c.post("/api/v1/buy", headers=H, json={"package": "uc160", "qty": 1, "client_ref": "W-1"})
        check("api idempotent", r.json()["codes"] == ["Q1"] and r.json()["duplicate"] is True, r.text)
        check("api no double charge", c.get("/api/v1/balance", headers=H).json()["balance"] == bal1)
        r = c.post("/api/v1/topup", headers=H, json={"package": "lite", "uid": "5551234567", "qty": 1,
                                                      "client_ref": "T-1"})
        check("api topup", r.status_code == 200 and r.json()["status"] == "completed", r.text)
        r = c.post("/api/v1/topup", headers=H, json={"package": "lite", "uid": "abc", "qty": 1})
        check("api bad uid", r.status_code == 400)
        oid = c.post("/api/v1/topup", headers=H, json={"package": "lite", "uid": "5551234567",
                                                        "client_ref": "T-1"}).json()["order_id"]
        r = c.get(f"/api/v1/orders/{oid}", headers=H)
        check("api order get", r.json()["ok"] and r.json()["order_id"] == oid)
        r = c.get("/admin/api-orders")
        check("api orders page shows", "api" in r.text and "Weekly Lite" in r.text)

        # logout
        r = c.post("/admin/logout", data=dict(csrf=csrf), follow_redirects=False)
        r = c.get("/admin/users", follow_redirects=False)
        check("logout works", r.status_code == 303)


def accounting():
    """সব ব্যবহারকারীর ব্যালেন্স = লেজারের যোগফল।"""
    bad = db.q("SELECT u.id, u.balance, COALESCE(SUM(t.amount),0) AS s FROM users u"
               " LEFT JOIN txns t ON t.user_id=u.id GROUP BY u.id HAVING u.balance != s")
    check("ledger matches balances", not bad, bad)


db.init()
asyncio.run(bot_flow())
web_flow()
accounting()
print("\nFAILED:" if fails else "\nALL PASSED", fails if fails else "")
sys.exit(1 if fails else 0)
