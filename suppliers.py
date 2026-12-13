"""টপআপ সাপ্লায়ার অ্যাডাপ্টার।

SUPPLIER=manual (ডিফল্ট) : অর্ডার 'pending' থাকে, অ্যাডমিন প্যানেল থেকে নিজে পূরণ করে "সম্পন্ন" চাপেন।
SUPPLIER=mock            : শুধু পরীক্ষার জন্য; আসলে কিছু পাঠায় না, সবসময় সফল দেখায় (UID ০০০০-এ শেষ হলে ব্যর্থ)।
SUPPLIER=http            : আপনার সাপ্লায়ারের API। নিচে HttpSupplier.topup() সাপ্লায়ারের ডকুমেন্ট অনুযায়ী মিলিয়ে নিন।
"""
import asyncio
from dataclasses import dataclass

import httpx

import db
from config import settings


@dataclass
class Result:
    status: str  # 'ok' | 'fail' | 'unknown'
    message: str = ""
    player: str = ""


class Supplier:
    name = "base"
    auto = True  # false হলে অর্ডার pending থাকে, অ্যাডমিন হাতে পূরণ করে

    async def topup(self, uid: str, pkg: dict, ref: str) -> Result:  # pragma: no cover
        raise NotImplementedError


class ManualSupplier(Supplier):
    name = "manual"
    auto = False


class MockSupplier(Supplier):
    name = "mock"

    async def topup(self, uid, pkg, ref):
        await asyncio.sleep(0.05)
        if uid.endswith("0000"):
            return Result("fail", "mock: UID ব্যর্থ")
        if uid.endswith("9999"):
            return Result("unknown", "mock: টাইমআউট")
        return Result("ok", "mock ok", player="TestPlayer")


class HttpSupplier(Supplier):
    """জেনেরিক HTTP সাপ্লায়ার। Shell Accounts পেজের সচল অ্যাকাউন্টগুলো ক্রমানুযায়ী চেষ্টা করা হয়
    (একটা নিশ্চিতভাবে ব্যর্থ হলে পরেরটা)। না থাকলে .env-এর SUPPLIER_URL/SUPPLIER_KEY ব্যবহার হয়।

    ⚠ টাইমআউট বা নেটওয়ার্ক এরর হলে ফলাফল 'unknown' ধরা হয়: আমরা আর কোনো অ্যাকাউন্টে রিট্রাই করি না
    এবং টাকা ফেরতও দিই না, কারণ টপআপ হয়তো আসলে চলে গেছে। অর্ডার 'review'-তে যায়, অ্যাডমিন দেখবেন।
    """
    name = "http"

    def _accounts(self) -> list[tuple[str, str]]:
        rows = db.q("SELECT api_base, api_key FROM shell_accounts WHERE active=1 AND api_base!=''"
                    " ORDER BY id")
        acc = [(r["api_base"], r["api_key"]) for r in rows]
        if not acc and settings.supplier_url:
            acc = [(settings.supplier_url, settings.supplier_key)]
        return acc

    async def topup(self, uid, pkg, ref):
        accounts = self._accounts()
        if not accounts:
            return Result("fail", "কোনো সাপ্লায়ার অ্যাকাউন্ট সেট করা নেই")
        last = Result("fail", "ব্যর্থ")
        async with httpx.AsyncClient(timeout=settings.supplier_timeout) as client:
            for base, key in accounts:
                # ===== সাপ্লায়ারের ডকুমেন্ট অনুযায়ী এই অংশ বদলান =====
                payload = {
                    "uid": uid,
                    "product": pkg.get("supplier_code") or pkg["code"],
                    "reference": ref,
                }
                headers = {"Authorization": f"Bearer {key}", "X-API-Key": key}
                # ===================================================
                try:
                    r = await client.post(base, json=payload, headers=headers)
                except (httpx.TimeoutException, httpx.TransportError) as e:
                    return Result("unknown", f"সংযোগ সমস্যা: {type(e).__name__}")
                try:
                    data = r.json()
                except ValueError:
                    data = {}
                st = str(data.get("status", "")).lower()
                if r.status_code == 200 and (data.get("success") is True
                                             or st in ("success", "completed", "ok", "done")):
                    return Result("ok", str(data.get("message", "ok")),
                                  player=str(data.get("player_name", "")))
                if r.status_code >= 500 or st in ("pending", "processing"):
                    return Result("unknown", f"সাপ্লায়ার উত্তর অস্পষ্ট (HTTP {r.status_code})")
                last = Result("fail", str(data.get("message") or f"HTTP {r.status_code}")[:200])
        return last


def get_supplier() -> Supplier:
    return {"mock": MockSupplier, "http": HttpSupplier}.get(settings.supplier, ManualSupplier)()
