"""টেলিগ্রাম বট।

BotCore      : কমান্ডের পুরো লজিক (Telegram ছাড়াই পরীক্ষা করা যায়)
TelegramRunner: Telethon-এর সাথে জোড়া; userbot (SESSION_STRING) বা অফিসিয়াল বট (BOT_TOKEN), দুটোতেই চলে।
"""
import asyncio
import logging
import random
import re
import time

import db, fulfil, state
import services as s
from config import settings

log = logging.getLogger("bot")

_CMD_RE = re.compile(r"^\s*[/!.]?([A-Za-z][A-Za-z0-9_]*)(?:@\w+)?(?:\s+(.*))?$", re.S)
_cmd_cache: dict = {"v": -1, "map": {}}


def command_map() -> dict:
    """কমান্ডের নাম -> কাজ (প্যানেলে বদলালে সাথে সাথে নতুনটা ধরে)।"""
    if _cmd_cache["v"] != s.CMD_VERSION:
        _cmd_cache.update(v=s.CMD_VERSION, map=s.get_command_map())
    return _cmd_cache["map"]


def parse_command(text: str):
    """ফেরত: (কাজ, args) অথবা None। কাজ যেমন 'rate', 'tp', 'signup'।"""
    m = _CMD_RE.match(text or "")
    if not m:
        return None
    action = command_map().get(m.group(1).lower())
    if not action:
        return None
    return action, (m.group(2) or "").split()


def _name_of(u) -> str:
    n = f"{getattr(u, 'first_name', '') or ''} {getattr(u, 'last_name', '') or ''}".strip()
    return n or getattr(u, "title", "") or ""


# --------------------------------------------------------------------- মেসেজ টেমপ্লেট
def help_text(user: dict) -> str:
    n = s.cn
    return (
        "📖 কমান্ড তালিকা\n"
        "━━━━━━━━━━━━━━\n"
        f"{n('rate')} — প্রাইস লিস্ট\n"
        f"{n('bal')} — ব্যালেন্স\n"
        f"{n('buy')} <প্যাকেজ> [সংখ্যা] — ভাউচার কোড কিনুন\n"
        f"{n('tp')} <UID> <প্যাকেজ> [সংখ্যা] — UID-তে টপআপ\n"
        f"{n('dep')} <TrxID> — টাকা জমা (bKash/Nagad-এ পাঠানোর পর)\n"
        f"{n('orders')} — শেষ ৫টি অর্ডার\n"
        f"{n('api')} — আপনার API key"
    )


SEP_LINE = "━" * 19


def rate_text(user: dict) -> str:
    """প্রাইস-লিস্ট: প্যানেলে পেস্ট করা ডিজাইন অনুযায়ী (হেডার, ━━━ দেওয়া ক্যাটাগরি, ☞ লাইন, ফুটার)।"""
    pk = [p for p in s.list_packages(active_only=True) if s.unit_price(p, user) > 0]
    if not pk:
        return "📋 এখনো কোনো প্যাকেজ যোগ করা হয়নি।"
    pk.sort(key=lambda p: (p["sort"], p["id"]))
    order, groups = [], {}
    for p in pk:
        c = p["category"] or "📦 PACKAGES"
        if c not in groups:
            groups[c] = []
            order.append(c)
        groups[c].append(p)
    out = [s.get_setting("price_header") or f"🔥 {settings.brand} - PRICE LIST 🔥"]
    for c in order:
        out += [SEP_LINE, c, SEP_LINE]
        for p in groups[c]:
            line = f"☞ {p['title']} ➪ {s.plain(s.unit_price(p, user))} BDT"
            if p["kind"] == "voucher" and s.available_count(p["id"]) == 0:
                line += " ❌"
            out.append(line)
    out.append(s.get_setting("price_footer") or f"{SEP_LINE}\n📩 Order: Send Your Player UID")
    return "\n".join(out)


def split_message(text: str, limit: int = 3800) -> list[str]:
    """টেলিগ্রামের ৪০৯৬ অক্ষরের সীমা এড়াতে লাইন ধরে ভাগ করা।"""
    parts, cur = [], ""
    for ln in text.split("\n"):
        if cur and len(cur) + len(ln) + 1 > limit:
            parts.append(cur)
            cur = ln
        else:
            cur = f"{cur}\n{ln}" if cur else ln
    if cur:
        parts.append(cur)
    return parts


def shell_receipt(o: dict, pkg: dict, user: dict) -> str:
    icon = {"completed": "✅", "partial": "⚠️", "failed": "❌"}.get(o["status"], "ℹ️")
    head = {"completed": "টপআপ সম্পন্ন", "partial": "আংশিক সম্পন্ন",
            "failed": "টপআপ ব্যর্থ (টাকা ফেরত)", "review": "যাচাই চলছে",
            "pending": "অর্ডার গৃহীত"}.get(o["status"], o["status"])
    lines = [f"{icon} {head}", "━━━━━━━━━━━━━━",
             f"🎮 UID: {o['target_uid']}",
             f"📦 প্যাকেজ: {pkg['title']} ×{o['qty']}",
             f"📊 ফলাফল: {o['done_qty']}/{o['qty']}"]
    if o.get("duration") is not None:
        lines.append(f"⏱ সময়: {o['duration']}s")
    lines.append(f"🧾 অর্ডার: #{o['id']}")
    lines.append(f"💳 ব্যালেন্স: {s.money(o['balance'])}")
    if o["status"] == "review":
        lines.append("\nসাপ্লায়ারের উত্তর স্পষ্ট নয়; অ্যাডমিন যাচাই করে জানাবেন। টাকা আপাতত আটকে আছে।")
    if o["status"] == "pending":
        lines.append("\nঅ্যাডমিন পূরণ করলে এখানেই জানানো হবে।")
    return "\n".join(lines)


# --------------------------------------------------------------------- মূল লজিক
class BotCore:
    def __init__(self) -> None:
        self._locks: dict[int, asyncio.Lock] = {}
        self._last: dict[int, float] = {}

    def lock_for(self, tg_id: int) -> asyncio.Lock:
        return self._locks.setdefault(tg_id, asyncio.Lock())

    def too_fast(self, tg_id: int) -> bool:
        t = time.monotonic()
        if t - self._last.get(tg_id, 0) < 0.7:
            return True
        self._last[tg_id] = t
        return False

    # ---- গ্রাহক
    async def customer(self, user: dict, cmd: str, args: list[str], ctx) -> None:
        kind = cmd
        if user["banned"]:
            return await ctx.reply("🚫 আপনার অ্যাকাউন্ট বন্ধ আছে।")
        try:
            async with self.lock_for(user["tg_id"] or user["id"]):
                user = s.get_user(user["id"])  # সর্বশেষ তথ্য
                await getattr(self, f"_c_{kind}")(user, args, ctx)
        except s.BotError as e:
            await ctx.reply(f"❌ {e}")
        except Exception:
            log.exception("customer command failed")
            await ctx.reply("❌ কিছু একটা সমস্যা হয়েছে, একটু পরে আবার চেষ্টা করুন।")

    async def _c_help(self, user, args, ctx):
        await ctx.reply(help_text(user))

    async def _c_rate(self, user, args, ctx):
        for part in split_message(rate_text(user)):
            await ctx.reply(part)

    async def _c_bal(self, user, args, ctx):
        role = "রিসেলার" if user["role"] == "reseller" else "সাধারণ"
        await ctx.reply(f"💰 ব্যালেন্স: {s.money(user['balance'])}\n👤 ধরন: {role}")

    async def _c_api(self, user, args, ctx):
        await ctx.reply(f"🔑 আপনার API key (কাউকে দেবেন না):\n{user['api_key']}")

    async def _c_orders(self, user, args, ctx):
        rows = s.q("SELECT o.id,o.qty,o.done_qty,o.status,o.target_uid,o.amount,p.title"
                   " FROM orders o JOIN packages p ON p.id=o.package_id"
                   " WHERE o.user_id=? ORDER BY o.id DESC LIMIT 5", (user["id"],))
        if not rows:
            return await ctx.reply("📭 এখনো কোনো অর্ডার নেই।")
        out = ["🧾 শেষ অর্ডারগুলো", "━━━━━━━━━━━━━━"]
        for r in rows:
            uid = f" UID {r['target_uid']}" if r["target_uid"] else ""
            out.append(f"#{r['id']} {r['title']} ×{r['qty']}{uid} — {r['status']} ({s.money(r['amount'])})")
        await ctx.reply("\n".join(out))

    async def _c_buy(self, user, args, ctx):
        if not args:
            raise s.BotError(f"ব্যবহার: {s.cn('buy')} <প্যাকেজ-কোড> [সংখ্যা]")
        qty = args[1] if len(args) > 1 else 1
        o = s.buy_voucher(user["id"], args[0], qty, source="bot")
        codes = "\n".join(f"`{c}`" for c in o["codes"])
        await ctx.reply(
            f"✅ কেনা সম্পন্ন\n━━━━━━━━━━━━━━\n"
            f"📦 {o['package']['title']} ×{o['qty']}\n"
            f"💳 খরচ: {s.money(o['amount'])} | ব্যালেন্স: {s.money(o['balance'])}\n"
            f"🧾 অর্ডার #{o['id']}\n\n🔑 কোড:\n{codes}",
            md=True,
        )

    async def _c_tp(self, user, args, ctx):
        if len(args) < 2:
            raise s.BotError(f"ব্যবহার: {s.cn('tp')} <UID> <প্যাকেজ-কোড> [সংখ্যা]")
        a, b = args[0], args[1]
        if a.isdigit() and len(a) >= 5:
            uid, code = a, b
        elif b.isdigit() and len(b) >= 5:
            uid, code = b, a
        else:
            raise s.BotError(f"UID সঠিক নয়। ব্যবহার: {s.cn('tp')} <UID> <প্যাকেজ-কোড> [সংখ্যা]")
        qty = args[2] if len(args) > 2 else 1
        from suppliers import get_supplier
        auto = get_supplier().auto
        o = s.create_shell_order(user["id"], code, uid, qty, source="bot",
                                 initial_status="processing" if auto else "pending")
        pkg = o["package"]
        h = await ctx.reply(f"⏳ প্রসেসিং হচ্ছে…\n🎮 UID: {uid}\n📦 {pkg['title']} ×{o['qty']}\n"
                            f"🧾 অর্ডার #{o['id']}")
        final = await fulfil.run_shell_order(o["id"])
        final["package"] = pkg
        await h.edit(shell_receipt(final, pkg, user))

    async def _c_dep(self, user, args, ctx):
        if not args:
            raise s.BotError(f"ব্যবহার: {s.cn('dep')} <TrxID>  (অথবা: {s.cn('dep')} bkash <TrxID>)")
        method, trx = (args[0], args[1]) if len(args) > 1 else ("", args[0])
        r = s.claim_deposit(user["id"], method, trx)
        if r["result"] == "credited":
            await ctx.reply(f"✅ {s.money(r['amount'])} যোগ হয়েছে।\n💳 নতুন ব্যালেন্স: {s.money(r['balance'])}")
        else:
            await ctx.reply("🕐 TrxID জমা নেওয়া হয়েছে। পেমেন্টের SMS আসা মাত্র ব্যালেন্সে টাকা যোগ হবে "
                            "এবং আপনাকে জানানো হবে।")

    # ---- অ্যাডমিন
    async def admin(self, cmd: str, args: list[str], target: dict | None, ctx) -> None:
        """target: {'tg_id','name','username','access_hash'} বা None"""
        kind = cmd
        try:
            await getattr(self, f"_a_{kind}")(args, target, ctx)
        except s.BotError as e:
            await ctx.reply(f"❌ {e}", secret=True)
        except Exception:
            log.exception("admin command failed")
            await ctx.reply("❌ অ্যাডমিন কমান্ডে সমস্যা হয়েছে (লগ দেখুন)।", secret=True)

    def _need_target(self, args, target):
        """target থাকলে সেটাই; না থাকলে args[0] কে tg_id ধরে। ফেরত: (user_dict|None, বাকি args, tg_id)"""
        if target:
            return target, args
        if args and args[0].lstrip("-").isdigit():
            return {"tg_id": int(args[0]), "name": "", "username": "", "access_hash": None}, args[1:]
        raise s.BotError("কার জন্য? ইউজারের চ্যাটে কমান্ড দিন, অথবা কমান্ডের পরে তার Telegram ID লিখুন।")

    async def _a_signup(self, args, target, ctx, role=None):
        t, _ = self._need_target(args, target)
        u, created = s.signup_user(t["tg_id"], t["name"], t["username"], t.get("access_hash"), role)
        who = u["name"] or u["username"] or u["tg_id"]
        await ctx.reply(
            ("✅ সাইনআপ সম্পন্ন" if created else "✅ আপডেট হয়েছে")
            + f"\n👤 {who}\n🆔 {u['tg_id']}\n🏷 ধরন: {u['role']}"
        )

    async def _a_special(self, args, target, ctx):
        await self._a_signup(args, target, ctx, role="reseller")

    async def _a_addbal(self, args, target, ctx):
        t, rest = self._need_target(args, target)
        if not rest:
            raise s.BotError(f"পরিমাণ লিখুন, যেমন: {s.cn('addbal')} 500 (বা -50)")
        u = s.get_user_by_tg(t["tg_id"])
        if not u:
            raise s.BotError(f"আগে সাইনআপ করান ({s.cn('signup')})")
        nb = s.admin_adjust(u["id"], s.to_cents(rest[0]), "বট কমান্ড")
        await ctx.reply(f"✅ ব্যালেন্স আপডেট: {s.money(nb)}")
        s.notify(u["tg_id"], f"💰 আপনার ব্যালেন্স আপডেট হয়েছে। নতুন ব্যালেন্স: {s.money(nb)}")

    async def _set_ban(self, args, target, ctx, flag):
        t, _ = self._need_target(args, target)
        u = s.get_user_by_tg(t["tg_id"])
        if not u:
            raise s.BotError("ইউজার পাওয়া যায়নি")
        s.set_banned(u["id"], flag)
        await ctx.reply("🚫 বন্ধ করা হয়েছে" if flag else "✅ চালু করা হয়েছে", secret=True)

    async def _a_ban(self, args, target, ctx):
        await self._set_ban(args, target, ctx, True)

    async def _a_unban(self, args, target, ctx):
        await self._set_ban(args, target, ctx, False)

    async def _a_user(self, args, target, ctx):
        t, _ = self._need_target(args, target)
        u = s.get_user_by_tg(t["tg_id"])
        if not u:
            raise s.BotError("ইউজার সাইনআপ করা নেই")
        await ctx.reply(f"👤 {u['name']} @{u['username']}\n🆔 {u['tg_id']}\n🏷 {u['role']}\n"
                        f"💰 {s.money(u['balance'])}\n🚫 বন্ধ: {'হ্যাঁ' if u['banned'] else 'না'}",
                        secret=True)

    async def _a_stock(self, args, target, ctx):
        rows = s.stock_summary()
        if not rows:
            raise s.BotError("কোনো ভাউচার প্যাকেজ নেই")
        await ctx.reply("📦 স্টক\n" + "\n".join(
            f"• {r['code']}: {r['available']} টি আছে ({r['sold']} বিক্রি)" for r in rows), secret=True)

    async def _resolve(self, args, refund: bool, ctx):
        if not args or not args[0].lstrip("#").isdigit():
            raise s.BotError(f"ব্যবহার: {s.cn('done')} <অর্ডার-নম্বর>  /  {s.cn('refund')} <অর্ডার-নম্বর>")
        oid = int(args[0].lstrip("#"))
        o = s.get_order(oid)
        if not o:
            raise s.BotError("অর্ডার পাওয়া যায়নি")
        done = 0 if refund else o["qty"]
        r = s.finalize_shell_order(oid, done, None, None, force_status="refunded" if refund else None)
        u = s.get_user(o["user_id"])
        pkg = s.get_package_by_id(o["package_id"])
        r["package"] = pkg
        s.notify(u["tg_id"], shell_receipt(r, pkg, u))
        await ctx.reply(f"✅ অর্ডার #{oid} → {r['status']}", secret=True)

    async def _a_done(self, args, target, ctx):
        await self._resolve(args, False, ctx)

    async def _a_refund(self, args, target, ctx):
        await self._resolve(args, True, ctx)


core = BotCore()


# --------------------------------------------------------------------- Telethon সংযোগ
class _Handle:
    def __init__(self, msg, md=False):
        self.msg = msg

    async def edit(self, text: str, md: bool = False):
        try:
            await self.msg.edit(text, parse_mode="md" if md else None)
        except Exception:
            log.warning("edit ব্যর্থ, নতুন মেসেজ পাঠানো হচ্ছে")
            await self.msg.respond(text, parse_mode="md" if md else None)


class _TgCtx:
    def __init__(self, event, runner, outgoing: bool):
        self.event, self.runner, self.outgoing = event, runner, outgoing

    async def reply(self, text: str, md: bool = False, secret: bool = False):
        pm = "md" if md else None
        if secret and self.outgoing:
            # কাস্টমারের চ্যাটে ব্যবসার গোপন তথ্য না দেখিয়ে নিজের Saved Messages-এ পাঠাই
            msg = await self.runner.client.send_message("me", text, parse_mode=pm)
        else:
            msg = await self.event.reply(text, parse_mode=pm)
        return _Handle(msg)


class TelegramRunner:
    def __init__(self) -> None:
        self.client = None
        self.me_id: int | None = None
        self.tasks: list[asyncio.Task] = []

    @property
    def connected(self) -> bool:
        return bool(self.client and self.client.is_connected() and self.me_id)

    async def start(self) -> None:
        from telethon import TelegramClient, events
        from telethon.sessions import StringSession

        self.events = events
        sess = StringSession(settings.session_string) if settings.session_string else StringSession()
        client = TelegramClient(sess, settings.api_id, settings.api_hash)
        client.flood_sleep_threshold = 120
        client.parse_mode = None
        if settings.bot_token:
            await client.start(bot_token=settings.bot_token)
        else:
            await client.connect()
            if not await client.is_user_authorized():
                raise RuntimeError("SESSION_STRING কাজ করছে না। gen_session.py দিয়ে নতুন বানান।")
        self.client = client
        me = await client.get_me()
        self.me_id = me.id
        state.owner_id = me.id if settings.userbot_mode else None
        if settings.userbot_mode:
            try:
                await client.get_dialogs(limit=200)  # নাম→এন্টিটি ক্যাশ গরম করা
            except Exception:
                log.warning("dialogs লোড করা যায়নি")
        self._register()
        self.tasks = [asyncio.create_task(self._outbox_loop(), name="outbox")]
        self.tasks.append(asyncio.create_task(self._watch(), name="watch"))
        log.info("টেলিগ্রাম চালু: %s (%s)", me.id, "userbot" if settings.userbot_mode else "bot")

    async def _watch(self):
        try:
            await self.client.disconnected
        except Exception:
            pass

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        if self.client:
            await self.client.disconnect()

    # ---- হ্যান্ডলার
    def _register(self) -> None:
        ev = self.events

        @self.client.on(ev.NewMessage(incoming=True, func=lambda e: e.is_private))
        async def _incoming(event):
            try:
                await self._on_incoming(event)
            except Exception:
                log.exception("incoming handler")

        if settings.userbot_mode:
            @self.client.on(ev.NewMessage(outgoing=True))
            async def _outgoing(event):
                try:
                    await self._on_outgoing(event)
                except Exception:
                    log.exception("outgoing handler")

    async def _on_incoming(self, event) -> None:
        sender = await event.get_sender()
        if sender is None or getattr(sender, "bot", False) or sender.id == self.me_id:
            return
        parsed = parse_command(event.raw_text or "")
        if not parsed:
            return
        cmd, args = parsed
        ctx = _TgCtx(event, self, outgoing=False)
        name, uname = _name_of(sender), getattr(sender, "username", "") or ""
        ahash = getattr(sender, "access_hash", None)

        if cmd in s.ADMIN_ACTIONS:
            if sender.id in settings.admin_ids:
                await core.admin(cmd, args, None, ctx)
            return

        user = s.get_user_by_tg(sender.id)
        if user is None:
            if settings.auto_signup:
                user, _ = s.signup_user(sender.id, name, uname, ahash)
            elif not settings.userbot_mode:
                await ctx.reply("🔒 আপনার অ্যাকাউন্ট এখনো চালু হয়নি। অ্যাডমিনের সাথে যোগাযোগ করুন।")
                return
            else:
                return  # userbot: অচেনা কেউ লিখলে চুপ থাকি
        else:
            s.touch_user(sender.id, name, uname, ahash)
        if core.too_fast(sender.id):
            return
        await core.customer(user, cmd, args, ctx)

    async def _on_outgoing(self, event) -> None:
        parsed = parse_command(event.raw_text or "")
        if not parsed or parsed[0] not in s.ADMIN_ACTIONS:
            return
        cmd, args = parsed
        target = None
        peer = None
        if event.is_reply:
            r = await event.get_reply_message()
            peer = await r.get_sender() if r else None
        elif event.is_private:
            peer = await event.get_chat()
        if peer is not None and getattr(peer, "id", None) and not getattr(peer, "bot", False) \
                and peer.id != self.me_id:
            target = {"tg_id": peer.id, "name": _name_of(peer),
                      "username": getattr(peer, "username", "") or "",
                      "access_hash": getattr(peer, "access_hash", None)}
        await core.admin(cmd, args, target, _TgCtx(event, self, outgoing=True))

    # ---- নোটিফিকেশন পাঠানো (প্যানেল/অর্ডার থেকে জমা হওয়া মেসেজ)
    async def _outbox_loop(self) -> None:
        from telethon import errors, types
        while True:
            try:
                rows = db.q("SELECT * FROM notifications WHERE status='pending' ORDER BY id LIMIT 20")
                for r in rows:
                    u = db.q1("SELECT access_hash FROM users WHERE tg_id=?", (r["tg_id"],))
                    peer = (types.InputPeerUser(r["tg_id"], u["access_hash"])
                            if u and u["access_hash"] else r["tg_id"])
                    try:
                        await self.client.send_message(peer, r["text"], parse_mode=None)
                        status, err = "sent", ""
                    except errors.FloodWaitError as e:
                        log.warning("FloodWait %ss", e.seconds)
                        await asyncio.sleep(min(e.seconds, 300))
                        break  # pending-ই থাকবে, পরে আবার চেষ্টা
                    except Exception as e:
                        status, err = "failed", f"{type(e).__name__}: {e}"[:200]
                    with db.tx() as c:
                        c.execute("UPDATE notifications SET status=?, error=?, sent_at=? WHERE id=?",
                                  (status, err, db.now(), r["id"]))
                    await asyncio.sleep(settings.send_interval + random.uniform(0, 0.4))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("outbox loop")
            await asyncio.sleep(2)
