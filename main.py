import asyncio
import contextlib
import logging

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware

import api, db, state, web
import services as s
from config import settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("main")


async def _telegram_forever() -> None:
    """শুরুতে সংযোগ না হলে প্রতি ৩০ সেকেন্ডে আবার চেষ্টা করে; ওয়েব প্যানেল তখনও চালু থাকে।"""
    from bot import TelegramRunner
    while True:
        runner = TelegramRunner()
        try:
            await runner.start()
            state.runner = runner
            return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("টেলিগ্রাম চালু হয়নি (%s: %s); ৩০ সেকেন্ড পরে আবার চেষ্টা", type(e).__name__, e)
            with contextlib.suppress(Exception):
                await runner.stop()
            await asyncio.sleep(30)


@contextlib.asynccontextmanager
async def lifespan(app):
    db.init()
    for w in settings.warnings:
        log.warning(w)
    n = s.recover_stuck_orders()
    if n:
        log.warning("%dটি অর্ডার 'processing' অবস্থায় আটকে ছিল; যাচাইয়ের জন্য 'review'-তে নেওয়া হয়েছে", n)
    task = None
    if settings.telegram_enabled:
        task = asyncio.create_task(_telegram_forever())
    else:
        log.warning("API_ID/API_HASH/SESSION_STRING (বা BOT_TOKEN) নেই; শুধু ওয়েব প্যানেল চলছে")
    yield
    if task:
        task.cancel()
    if state.runner:
        await state.runner.stop()


app = Starlette(
    routes=web.routes + api.routes,
    middleware=[Middleware(SessionMiddleware, secret_key=settings.secret_key, same_site="lax",
                           https_only=settings.cookie_secure, max_age=60 * 60 * 12)],
    lifespan=lifespan,
)
