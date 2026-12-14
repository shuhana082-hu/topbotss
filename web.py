"""অ্যাডমিন প্যানেল + স্ট্যাটাস + SMS ওয়েবহুক (Starlette)।"""
import functools
import json
import logging
import secrets
import time
from urllib.parse import urlencode

from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Route
from starlette.templating import Jinja2Templates

import db, state
import services as s
from bot import shell_receipt
from config import BASE_DIR, settings

log = logging.getLogger("web")
templates = Jinja2Templates(directory=str(BASE_DIR))
templates.env.filters["money"] = s.money
templates.env.filters["fromjson"] = lambda v: json.loads(v) if v else []
templates.env.globals["fmt"] = s.fmt

STATUS_BN = {
    "pending": "অপেক্ষমাণ", "processing": "চলছে", "completed": "সম্পন্ন", "partial": "আংশিক",
    "failed": "ব্যর্থ", "refunded": "ফেরত", "review": "যাচাই দরকার",
    "unused": "অব্যবহৃত", "used": "ব্যবহৃত", "ignored": "উপেক্ষিত",
    "sent": "পাঠানো হয়েছে", "rejected": "বাতিল",
}
templates.env.filters["bn"] = lambda v: STATUS_BN.get(v, v)

PER = 40
_login_fails: dict[str, list[float]] = {}  # ip -> [গণনা, লক-শেষ-সময়]


# ------------------------------------------------------------------ সাহায্যকারী
def flash(request, msg: str) -> None:
    request.session["flash"] = msg


def redirect(url: str):
    return RedirectResponse(url, status_code=303)


def render(request, name: str, **ctx):
    base = {
        "brand": settings.brand,
        "csrf": request.session.get("csrf", ""),
        "flash": request.session.pop("flash", None),
        "bot_online": state.bot_connected(),
        "supplier": settings.supplier,
        "active": ctx.pop("active", ""),
    }
    return templates.TemplateResponse(request, name, {**base, **ctx})


def admin(handler):
    @functools.wraps(handler)
    async def wrapper(request):
        if not request.session.get("admin"):
            return redirect("/admin/login")
        if request.method == "POST":
            form = await request.form()
            tok = str(form.get("csrf", ""))
            if not secrets.compare_digest(tok, request.session.get("csrf", "x")):
                return PlainTextResponse("নিরাপত্তা টোকেন মেলেনি। পেজ রিফ্রেশ করে আবার চেষ্টা করুন।", 403)
        try:
            return await handler(request)
        except s.BotError as e:
            flash(request, f"❌ {e}")
            return redirect(request.headers.get("referer") or "/admin/dashboard")
    return wrapper


def client_ip(request) -> str:
    xf = request.headers.get("x-forwarded-for", "")
    return xf.split(",")[0].strip() or (request.client.host if request.client else "?")


def page_args(request) -> int:
    try:
        return max(1, int(request.query_params.get("page", 1)))
    except ValueError:
        return 1


def pager_ctx(page: int, total: int, params: dict) -> dict:
    pages = max(1, (total + PER - 1) // PER)
    clean = {k: v for k, v in params.items() if v not in ("", None)}
    return {"page": page, "pages": pages, "total": total, "qs": urlencode(clean)}


def _int(v, default=0) -> int:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


# ------------------------------------------------------------------ পাবলিক
async def status_page(request):
    return JSONResponse({
        "status": f"{settings.brand} engine is active & running!",
        "bot_connected": state.bot_connected(),
        "supplier": settings.supplier,
    })


async def health(request):
    return PlainTextResponse("ok")


async def sms_webhook(request):
    if not settings.webhook_secret:
        return JSONResponse({"error": "webhook disabled"}, status_code=503)
    given = request.headers.get("x-webhook-secret") or request.query_params.get("key", "")
    if not secrets.compare_digest(given, settings.webhook_secret):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    sender = body = ""
    ctype = request.headers.get("content-type", "")
    try:
        if "json" in ctype:
            data = await request.json()
        elif "form" in ctype:
            data = dict(await request.form())
        else:
            data = {"message": (await request.body()).decode("utf-8", "ignore")}
    except Exception:
        return JSONResponse({"error": "bad body"}, status_code=400)
    if isinstance(data, dict):
        for k in ("from", "sender", "address", "number"):
            if data.get(k):
                sender = str(data[k])
                break
        for k in ("message", "text", "body", "content", "sms"):
            if data.get(k):
                body = str(data[k])
                break
    try:
        r = s.ingest_sms(sender, body)
    except s.BotError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    if r["result"] == "credited":
        s.notify(r["user"]["tg_id"],
                 f"✅ {s.money(r['amount'])} যোগ হয়েছে (TrxID {r['trx_id']})।\n"
                 f"💳 নতুন ব্যালেন্স: {s.money(r['balance'])}")
    return JSONResponse({"ok": True, "result": r["result"]})


# ------------------------------------------------------------------ লগইন
async def login(request):
    if request.method == "POST":
        form = await request.form()
        ip = client_ip(request)
        rec = _login_fails.get(ip, [0, 0.0])
        if rec[1] > time.time():
            flash(request, "অনেকবার ভুল হয়েছে। কিছুক্ষণ পরে চেষ্টা করুন।")
            return redirect("/admin/login")
        ok_u = secrets.compare_digest(str(form.get("username", "")), settings.admin_user)
        ok_p = secrets.compare_digest(str(form.get("password", "")), settings.admin_password)
        if ok_u and ok_p:
            _login_fails.pop(ip, None)
            request.session.clear()
            request.session["admin"] = True
            request.session["csrf"] = secrets.token_hex(16)
            return redirect("/admin/dashboard")
        rec[0] += 1
        if rec[0] >= 5:
            rec = [0, time.time() + 300]
        _login_fails[ip] = rec
        flash(request, "ইউজারনেম বা পাসওয়ার্ড ভুল")
        return redirect("/admin/login")
    return render(request, "login.html")


async def logout(request):
    if request.method == "POST":
        request.session.clear()
    return redirect("/admin/login")


# ------------------------------------------------------------------ ড্যাশবোর্ড / স্টেটমেন্ট
@admin
async def root_redirect(request):
    return redirect("/admin/dashboard")


@admin
async def dashboard(request):
    return render(request, "dashboard.html", active="dashboard", st=s.dashboard_stats(),
                  daily=s.daily_profit(7))


@admin
async def statements(request):
    page = page_args(request)
    uid = _int(request.query_params.get("user"))
    rows, total = s.list_txns(uid or None, page, 50)
    return render(request, "statements.html", active="statements", daily=s.daily_profit(30),
                  txns=rows, uid=uid or "", **pager_ctx(page, total, {"user": uid or ""}))


# ------------------------------------------------------------------ ইউজার
@admin
async def users(request):
    page = page_args(request)
    search = request.query_params.get("q", "").strip()
    where, args = "1=1", []
    if search:
        where = "(name LIKE ? OR username LIKE ? OR CAST(tg_id AS TEXT)=? OR CAST(id AS TEXT)=?)"
        args = [f"%{search}%", f"%{search}%", search, search]
    total = db.scalar(f"SELECT COUNT(*) FROM users WHERE {where}", tuple(args))
    rows = db.q(f"SELECT * FROM users WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                tuple(args) + (PER, (page - 1) * PER))
    return render(request, "users.html", active="users", rows=rows, q=search,
                  **pager_ctx(page, total, {"q": search}))


@admin
async def user_create(request):
    f = await request.form()
    tg = _int(f.get("tg_id")) or None
    u = s.create_panel_user(f.get("name", ""), f.get("role", "user"), tg)
    flash(request, "✅ ইউজার যোগ হয়েছে")
    return redirect(f"/admin/users/{u['id']}")


@admin
async def user_detail(request):
    uid = int(request.path_params["uid"])
    u = s.get_user(uid)
    if not u:
        flash(request, "❌ ইউজার পাওয়া যায়নি")
        return redirect("/admin/users")
    orders = db.q("SELECT o.*, p.title AS pkg_title, p.code AS pkg_code FROM orders o"
                  " JOIN packages p ON p.id=o.package_id WHERE o.user_id=? ORDER BY o.id DESC LIMIT 10",
                  (uid,))
    txns, _ = s.list_txns(uid, 1, 15)
    deps = db.q("SELECT * FROM deposits WHERE user_id=? ORDER BY id DESC LIMIT 10", (uid,))
    return render(request, "user_detail.html", active="users", u=u, orders=orders, txns=txns,
                  deps=deps, new_key=request.session.pop("new_key", None))


@admin
async def user_action(request):
    uid = int(request.path_params["uid"])
    act = request.path_params["act"]
    f = await request.form()
    u = s.get_user(uid)
    if not u:
        raise s.BotError("ইউজার পাওয়া যায়নি")
    if act == "balance":
        delta = s.to_cents(f.get("amount", "0"))
        if f.get("op") == "sub":
            delta = -delta
        nb = s.admin_adjust(uid, delta, str(f.get("note", ""))[:200])
        s.notify(u["tg_id"], f"💰 আপনার ব্যালেন্স আপডেট হয়েছে। নতুন ব্যালেন্স: {s.money(nb)}")
        flash(request, f"✅ নতুন ব্যালেন্স {s.money(nb)}")
    elif act == "role":
        s.set_role(uid, f.get("role", "user"))
        flash(request, "✅ রোল বদলানো হয়েছে")
    elif act == "ban":
        s.set_banned(uid, f.get("flag") == "1")
        flash(request, "✅ আপডেট হয়েছে")
    elif act == "note":
        s.set_note(uid, str(f.get("note", "")))
        flash(request, "✅ নোট সেভ হয়েছে")
    elif act == "apikey":
        request.session["new_key"] = s.regen_api_key(uid)
        flash(request, "✅ নতুন API key তৈরি হয়েছে (পুরনোটা আর চলবে না)")
    return redirect(f"/admin/users/{uid}")


# ------------------------------------------------------------------ অর্ডার
async def _orders_page(request, title: str, active: str, fixed_source: str = ""):
    page = page_args(request)
    status = request.query_params.get("status", "")
    search = request.query_params.get("q", "").strip()
    rows, total = s.list_orders(status, fixed_source, search, page, PER)
    return render(request, "orders.html", active=active, title=title, rows=rows, status=status,
                  q=search, base=request.url.path,
                  **pager_ctx(page, total, {"status": status, "q": search}))


@admin
async def orders(request):
    return await _orders_page(request, "Orders", "orders")


@admin
async def api_orders(request):
    return await _orders_page(request, "API Orders", "api_orders", "api")


@admin
async def order_detail(request):
    oid = int(request.path_params["oid"])
    o = s.get_order(oid)
    if not o:
        raise s.BotError("অর্ডার পাওয়া যায়নি")
    return render(request, "order_detail.html", active="orders", o=o, u=s.get_user(o["user_id"]),
                  p=s.get_package_by_id(o["package_id"]))


@admin
async def order_resolve(request):
    oid = int(request.path_params["oid"])
    f = await request.form()
    o = s.get_order(oid)
    if not o:
        raise s.BotError("অর্ডার পাওয়া যায়নি")
    refund = f.get("action") == "refund"
    done = 0 if refund else _int(f.get("done"), o["qty"])
    r = s.finalize_shell_order(oid, done, None, None, force_status="refunded" if refund else None)
    u, pkg = s.get_user(o["user_id"]), s.get_package_by_id(o["package_id"])
    s.notify(u["tg_id"], shell_receipt(r, pkg, u))
    flash(request, f"✅ অর্ডার #{oid} → {STATUS_BN.get(r['status'], r['status'])}")
    return redirect(request.headers.get("referer") or "/admin/orders")


# ------------------------------------------------------------------ ডিপোজিট / SMS
@admin
async def deposits(request):
    pend = db.q("SELECT d.*, u.name, u.username, u.tg_id FROM deposits d JOIN users u ON u.id=d.user_id"
                " WHERE d.status='pending' ORDER BY d.id")
    recent = db.q("SELECT d.*, u.name, u.username FROM deposits d JOIN users u ON u.id=d.user_id"
                  " WHERE d.status!='pending' ORDER BY d.id DESC LIMIT 30")
    sms = db.q("SELECT * FROM sms ORDER BY id DESC LIMIT 50")
    return render(request, "deposits.html", active="deposits", pend=pend, recent=recent, sms=sms,
                  webhook_on=bool(settings.webhook_secret))


@admin
async def deposit_action(request):
    did = int(request.path_params["did"])
    act = request.path_params["act"]
    f = await request.form()
    if act == "approve":
        r = s.approve_deposit(did, s.to_cents(f.get("amount", "0")))
        s.notify(r["user"]["tg_id"], f"✅ {s.money(r['amount'])} যোগ হয়েছে (TrxID {r['trx_id']})।\n"
                                     f"💳 নতুন ব্যালেন্স: {s.money(r['balance'])}")
        flash(request, "✅ ব্যালেন্সে যোগ হয়েছে")
    else:
        r = s.reject_deposit(did)
        s.notify(r["user"]["tg_id"], f"❌ আপনার ডিপোজিট (TrxID {r['trx_id']}) যাচাই হয়নি। "
                                     "সমস্যা থাকলে অ্যাডমিনের সাথে যোগাযোগ করুন।")
        flash(request, "ডিপোজিট বাতিল করা হয়েছে")
    return redirect("/admin/deposits")


@admin
async def sms_add(request):
    f = await request.form()
    r = s.ingest_sms(str(f.get("sender", "")), str(f.get("body", "")))
    if r["result"] == "credited":
        s.notify(r["user"]["tg_id"], f"✅ {s.money(r['amount'])} যোগ হয়েছে (TrxID {r['trx_id']})।\n"
                                     f"💳 নতুন ব্যালেন্স: {s.money(r['balance'])}")
    flash(request, {"credited": "✅ SMS মিলেছে, ব্যালেন্স যোগ হয়েছে",
                    "stored": "✅ SMS সেভ হয়েছে (ইউজারের TrxID জমার অপেক্ষায়)",
                    "duplicate": "এই TrxID-র SMS আগেই আছে",
                    "ignored": "SMS-এ টাকা-পাওয়ার তথ্য/TrxID পাওয়া যায়নি, উপেক্ষিত"}[r["result"]])
    return redirect("/admin/deposits")


# ------------------------------------------------------------------ প্যাকেজ / স্টক
@admin
async def packages(request):
    edit = s.get_package_by_id(_int(request.query_params.get("edit"))) if request.query_params.get("edit") else None
    return render(request, "packages.html", active="packages", rows=s.list_packages(), edit=edit,
                  price_header=s.get_setting("price_header"), price_footer=s.get_setting("price_footer"))


@admin
async def package_save(request):
    f = dict(await request.form())
    pid = _int(f.get("id")) or None
    s.save_package(f, pid)
    flash(request, "✅ প্যাকেজ সেভ হয়েছে")
    return redirect("/admin/packages")


@admin
async def package_delete(request):
    r = s.delete_package(int(request.path_params["pid"]))
    flash(request, "✅ মুছে ফেলা হয়েছে" if r == "deleted" else
          "অর্ডার/স্টক থাকায় মোছা যায়নি; প্যাকেজটি বন্ধ (inactive) করা হয়েছে")
    return redirect("/admin/packages")


@admin
async def package_import(request):
    f = await request.form()
    ok, errs = s.import_packages(str(f.get("text", "")))
    flash(request, f"✅ {ok}টি প্যাকেজ ইমপোর্ট হয়েছে" + (" | " + "; ".join(errs[:5]) if errs else ""))
    return redirect("/admin/packages")


@admin
async def package_import_design(request):
    f = await request.form()
    r = s.import_price_design(str(f.get("text", "")), str(f.get("kind", "shell")),
                              str(f.get("mode", "user")), f.get("save_texts") == "1")
    msg = f"✅ {r['created']}টি নতুন, {r['updated']}টি হালনাগাদ (মোট {r['total']}টি লাইন)"
    if r["errors"]:
        msg += " | ⚠ বোঝা যায়নি: " + "; ".join(r["errors"][:5])
    flash(request, msg)
    return redirect("/admin/packages")


@admin
async def price_texts_save(request):
    f = await request.form()
    s.set_setting("price_header", str(f.get("price_header", "")).strip())
    s.set_setting("price_footer", str(f.get("price_footer", "")).strip())
    flash(request, "✅ প্রাইস লিস্টের হেডার/ফুটার সেভ হয়েছে")
    return redirect("/admin/packages")


@admin
async def commands_page(request):
    names = s.get_command_names()
    rows = [{"action": a, "group": g, "label": lbl, "names": ", ".join(names.get(a, [])),
             "default": ", ".join(d)} for a, g, lbl, d in s.CMD_ACTIONS]
    return render(request, "commands.html", active="commands", rows=rows)


@admin
async def commands_save(request):
    f = await request.form()
    s.save_commands({a: str(f.get("cmd_" + a, "")) for a, *_ in s.CMD_ACTIONS})
    flash(request, "✅ কমান্ডগুলো সেভ হয়েছে। এখন থেকেই নতুন নামে কাজ করবে।")
    return redirect("/admin/commands")


@admin
async def commands_reset(request):
    s.reset_commands()
    flash(request, "✅ সব কমান্ড ডিফল্ট নামে ফেরানো হয়েছে")
    return redirect("/admin/commands")


@admin
async def vouchers(request):
    pkgs = s.list_packages(kind="voucher")
    pid = _int(request.query_params.get("package")) or (pkgs[0]["id"] if pkgs else 0)
    codes = db.q("SELECT * FROM vouchers WHERE package_id=? AND status='available' ORDER BY id LIMIT 300",
                 (pid,)) if pid else []
    return render(request, "vouchers.html", active="vouchers", pkgs=pkgs, pid=pid, codes=codes)


@admin
async def vouchers_add(request):
    f = await request.form()
    pid = _int(f.get("package_id"))
    added, dup = s.add_vouchers(pid, str(f.get("codes", "")))
    flash(request, f"✅ {added}টি কোড যোগ হয়েছে" + (f", {dup}টি আগেই ছিল (বাদ)" if dup else ""))
    return redirect(f"/admin/vouchers?package={pid}")


@admin
async def voucher_void(request):
    s.void_voucher(int(request.path_params["vid"]))
    flash(request, "✅ কোডটি বাতিল করা হয়েছে")
    return redirect(request.headers.get("referer") or "/admin/vouchers")


@admin
async def stock(request):
    return render(request, "stock.html", active="stock", rows=s.stock_summary())


# ------------------------------------------------------------------ শেল অ্যাকাউন্ট
@admin
async def shell_accounts(request):
    return render(request, "shell_accounts.html", active="shell",
                  rows=db.q("SELECT * FROM shell_accounts ORDER BY id"))


@admin
async def shell_account_action(request):
    act = request.path_params.get("act", "add")
    f = await request.form()
    if act == "add":
        label = str(f.get("label", "")).strip()
        if not label:
            raise s.BotError("লেবেল দিন")
        with db.tx() as c:
            c.execute("INSERT INTO shell_accounts(label,api_base,api_key,note,created_at) VALUES(?,?,?,?,?)",
                      (label, str(f.get("api_base", "")).strip(), str(f.get("api_key", "")).strip(),
                       str(f.get("note", ""))[:300], db.now()))
        flash(request, "✅ যোগ হয়েছে")
    else:
        aid = int(request.path_params["aid"])
        with db.tx() as c:
            if act == "toggle":
                c.execute("UPDATE shell_accounts SET active=1-active WHERE id=?", (aid,))
            elif act == "delete":
                c.execute("DELETE FROM shell_accounts WHERE id=?", (aid,))
        flash(request, "✅ আপডেট হয়েছে")
    return redirect("/admin/shell-accounts")


# ------------------------------------------------------------------ নোটিফিকেশন
@admin
async def notifications(request):
    rows = db.q("SELECT * FROM notifications ORDER BY id DESC LIMIT 50")
    pending = db.scalar("SELECT COUNT(*) FROM notifications WHERE status='pending'")
    return render(request, "notifications.html", active="notifications", rows=rows, pending=pending)


@admin
async def notification_send(request):
    f = await request.form()
    text = str(f.get("text", "")).strip()
    if not text:
        raise s.BotError("মেসেজ লিখুন")
    target = str(f.get("target_id", "")).strip() or str(f.get("target", "all"))
    if target.isdigit():
        u = s.get_user_by_tg(int(target))
        if not u:
            raise s.BotError("এই Telegram ID-র ইউজার নেই")
        s.notify(u["tg_id"], text)
        n = 1
    else:
        n = s.broadcast(text, "" if target == "all" else target)
    flash(request, f"✅ {n}টি মেসেজ পাঠানোর লাইনে দেওয়া হয়েছে")
    return redirect("/admin/notifications")



# ------------------------------------------------------------------ টেলিগ্রাম লগইন (SESSION_STRING বানানো)
_tg: dict = {}  # একটি অপেক্ষমাণ লগইনের অবস্থা: client, phone, hash, stage


async def _tg_reset():
    c = _tg.pop("client", None)
    _tg.clear()
    if c:
        try:
            await c.disconnect()
        except Exception:
            pass


@admin
async def tg_login(request):
    return render(request, "telegram.html", active="tglogin", stage=_tg.get("stage", "phone"),
                  phone=_tg.get("phone", ""), session=request.session.pop("tg_session", None),
                  has_api=bool(settings.api_id and settings.api_hash),
                  userbot_running=state.bot_connected() and settings.userbot_mode)


@admin
async def tg_send(request):
    from telethon import TelegramClient
    from telethon.errors import FloodWaitError, PhoneNumberInvalidError
    from telethon.sessions import StringSession
    if not (settings.api_id and settings.api_hash):
        raise s.BotError("আগে Render-এ API_ID ও API_HASH বসান")
    f = await request.form()
    phone = str(f.get("phone", "")).strip().replace(" ", "")
    if not phone.startswith("+") or not phone[1:].isdigit():
        raise s.BotError("ফোন নাম্বার দেশের কোডসহ দিন, যেমন +8801XXXXXXXXX")
    await _tg_reset()
    client = TelegramClient(StringSession(), settings.api_id, settings.api_hash)
    try:
        await client.connect()
        sent = await client.send_code_request(phone)
    except PhoneNumberInvalidError:
        await client.disconnect()
        raise s.BotError("ফোন নাম্বার সঠিক নয়")
    except FloodWaitError as e:
        await client.disconnect()
        raise s.BotError(f"টেলিগ্রাম {e.seconds} সেকেন্ড অপেক্ষা করতে বলছে, পরে চেষ্টা করুন")
    except Exception as e:
        await client.disconnect()
        raise s.BotError(f"কোড পাঠানো যায়নি ({type(e).__name__})। API_ID/API_HASH ঠিক আছে কি দেখুন")
    _tg.update(client=client, phone=phone, hash=sent.phone_code_hash, stage="code")
    flash(request, "✅ টেলিগ্রাম অ্যাপে একটা কোড গেছে, নিচে বসান")
    return redirect("/admin/telegram")


@admin
async def tg_code(request):
    from telethon.errors import (PhoneCodeExpiredError, PhoneCodeInvalidError,
                                 SessionPasswordNeededError)
    if not _tg.get("client"):
        raise s.BotError("আগে ফোন নাম্বার দিন")
    f = await request.form()
    code = str(f.get("code", "")).strip().replace(" ", "").replace("-", "")
    client = _tg["client"]
    try:
        await client.sign_in(_tg["phone"], code, phone_code_hash=_tg["hash"])
    except SessionPasswordNeededError:
        _tg["stage"] = "password"
        flash(request, "এই অ্যাকাউন্টে টু-স্টেপ পাসওয়ার্ড আছে, সেটা দিন")
        return redirect("/admin/telegram")
    except PhoneCodeInvalidError:
        raise s.BotError("কোড ভুল, আবার দিন")
    except PhoneCodeExpiredError:
        await _tg_reset()
        raise s.BotError("কোডের মেয়াদ শেষ, নতুন করে শুরু করুন")
    return await _tg_finish(request)


@admin
async def tg_password(request):
    from telethon.errors import PasswordHashInvalidError
    if not _tg.get("client"):
        raise s.BotError("আগে ফোন নাম্বার দিন")
    f = await request.form()
    try:
        await _tg["client"].sign_in(password=str(f.get("password", "")))
    except PasswordHashInvalidError:
        raise s.BotError("পাসওয়ার্ড ভুল")
    return await _tg_finish(request)


async def _tg_finish(request):
    client = _tg["client"]
    me = await client.get_me()
    request.session["tg_session"] = client.session.save()
    log.info("টেলিগ্রাম সেশন বানানো হয়েছে: %s", me.id)
    await _tg_reset()
    flash(request, f"✅ লগইন সফল: {me.first_name or ''} (ID {me.id})")
    return redirect("/admin/telegram")


@admin
async def tg_cancel(request):
    await _tg_reset()
    return redirect("/admin/telegram")


routes = [
    Route("/", status_page),
    Route("/health", health),
    Route("/webhook/sms", sms_webhook, methods=["POST"]),
    Route("/admin", root_redirect),
    Route("/admin/login", login, methods=["GET", "POST"]),
    Route("/admin/logout", logout, methods=["POST"]),
    Route("/admin/dashboard", dashboard),
    Route("/admin/statements", statements),
    Route("/admin/users", users),
    Route("/admin/users/create", user_create, methods=["POST"]),
    Route("/admin/users/{uid:int}", user_detail),
    Route("/admin/users/{uid:int}/{act}", user_action, methods=["POST"]),
    Route("/admin/orders", orders),
    Route("/admin/orders/{oid:int}", order_detail),
    Route("/admin/orders/{oid:int}/resolve", order_resolve, methods=["POST"]),
    Route("/admin/api-orders", api_orders),
    Route("/admin/deposits", deposits),
    Route("/admin/deposits/sms", sms_add, methods=["POST"]),
    Route("/admin/deposits/{did:int}/{act}", deposit_action, methods=["POST"]),
    Route("/admin/packages", packages),
    Route("/admin/packages/save", package_save, methods=["POST"]),
    Route("/admin/packages/import", package_import, methods=["POST"]),
    Route("/admin/packages/import-design", package_import_design, methods=["POST"]),
    Route("/admin/packages/texts", price_texts_save, methods=["POST"]),
    Route("/admin/packages/{pid:int}/delete", package_delete, methods=["POST"]),
    Route("/admin/commands", commands_page),
    Route("/admin/commands/save", commands_save, methods=["POST"]),
    Route("/admin/commands/reset", commands_reset, methods=["POST"]),
    Route("/admin/vouchers", vouchers),
    Route("/admin/vouchers/add", vouchers_add, methods=["POST"]),
    Route("/admin/vouchers/{vid:int}/void", voucher_void, methods=["POST"]),
    Route("/admin/stock", stock),
    Route("/admin/shell-accounts", shell_accounts),
    Route("/admin/shell-accounts/add", shell_account_action, methods=["POST"],
          name="shell_add"),
    Route("/admin/shell-accounts/{aid:int}/{act}", shell_account_action, methods=["POST"]),
    Route("/admin/notifications", notifications),
    Route("/admin/notifications/send", notification_send, methods=["POST"]),
    Route("/admin/telegram", tg_login),
    Route("/admin/telegram/send", tg_send, methods=["POST"]),
    Route("/admin/telegram/code", tg_code, methods=["POST"]),
    Route("/admin/telegram/password", tg_password, methods=["POST"]),
    Route("/admin/telegram/cancel", tg_cancel, methods=["POST"]),
]
