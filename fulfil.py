"""শেল টপআপ অর্ডার প্রসেস করা (বট, ওয়েব প্যানেল ও API তিনটাই এটা ব্যবহার করে)।"""
import time

import services as s
from suppliers import get_supplier


async def run_shell_order(order_id: int) -> dict:
    """অর্ডারটা সাপ্লায়ারে পাঠায়। ম্যানুয়াল সাপ্লায়ার হলে 'pending' রেখে দেয়।
    ফেরত: আপডেট হওয়া অর্ডার (এবং balance)।"""
    order = s.get_order(order_id)
    if order is None:
        raise s.BotError("অর্ডার পাওয়া যায়নি")
    pkg = s.get_package_by_id(order["package_id"])
    sup = get_supplier()
    if not sup.auto:
        s.notify_admins(f"🆕 নতুন টপআপ অর্ডার #{order_id} — UID {order['target_uid']}, "
                        f"{pkg['title']} ×{order['qty']}। প্যানেল থেকে পূরণ করুন।")
        o = s.get_order(order_id)
        o["balance"] = s.get_user(order["user_id"])["balance"]
        return o

    s.set_processing(order_id)
    t0 = time.monotonic()
    ok, unknown = 0, False
    results: list[dict] = []
    for i in range(order["qty"]):
        try:
            res = await sup.topup(order["target_uid"], pkg, f"{order_id}-{i + 1}")
        except Exception as e:  # সাপ্লায়ার কোড ভেঙে গেলে অনিশ্চিত ধরি
            from suppliers import Result
            res = Result("unknown", f"অভ্যন্তরীণ ত্রুটি: {type(e).__name__}")
        results.append({"n": i + 1, "status": res.status, "message": res.message,
                        "player": res.player})
        if res.status == "ok":
            ok += 1
        elif res.status == "unknown":
            unknown = True
            break
    dur = round(time.monotonic() - t0, 1)
    if unknown:
        s.mark_review(order_id, ok, results, dur)
        s.notify_admins(f"⚠ অর্ডার #{order_id} যাচাই দরকার (সাপ্লায়ারের উত্তর অনিশ্চিত)। "
                        "ডবল টপআপ এড়াতে টাকা আটকে আছে; প্যানেলে দেখুন।")
        o = s.get_order(order_id)
        o["balance"] = s.get_user(order["user_id"])["balance"]
        return o
    return s.finalize_shell_order(order_id, ok, results, dur)
