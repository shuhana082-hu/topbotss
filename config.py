"""সব সেটিংস এখান থেকে পড়া হয়। মান বসান .env ফাইলে বা হোস্টিং-এর Environment Variables-এ।"""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv() -> None:
    p = BASE_DIR / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()


def _s(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _i(name: str, default: int = 0) -> int:
    try:
        return int(_s(name, str(default)))
    except ValueError:
        return default


def _f(name: str, default: float = 0.0) -> float:
    try:
        return float(_s(name, str(default)))
    except ValueError:
        return default


def _b(name: str, default: bool = False) -> bool:
    v = _s(name, "1" if default else "0").lower()
    return v in ("1", "true", "yes", "on")


class Settings:
    def __init__(self) -> None:
        self.warnings: list[str] = []

        self.brand = _s("BRAND_NAME", "TopupBot")
        self.currency = _s("CURRENCY", "৳")
        self.tz_offset = _i("TZ_OFFSET_HOURS", 6)  # বাংলাদেশ = +6
        self.port = _i("PORT", 8000)
        self.db_path = _s("DB_PATH", str(BASE_DIR / "data" / "topup.db"))

        # ---- ওয়েব / অ্যাডমিন
        self.admin_user = _s("ADMIN_USER", "admin")
        self.admin_password = _s("ADMIN_PASSWORD")
        if not self.admin_password:
            self.admin_password = secrets.token_urlsafe(9)
            self.generated_password = True
            self.warnings.append(
                "ADMIN_PASSWORD সেট করা নেই। এই রান-এর জন্য অস্থায়ী পাসওয়ার্ড: "
                + self.admin_password
            )
        else:
            self.generated_password = False
        self.secret_key = _s("SECRET_KEY")
        if not self.secret_key:
            self.secret_key = secrets.token_hex(32)
            self.warnings.append(
                "SECRET_KEY সেট করা নেই; রিস্টার্ট দিলে অ্যাডমিন লগইন সেশন মুছে যাবে।"
            )
        self.cookie_secure = _b("COOKIE_SECURE", False)
        self.webhook_secret = _s("WEBHOOK_SECRET")
        if not self.webhook_secret:
            self.warnings.append(
                "WEBHOOK_SECRET সেট করা নেই, তাই /webhook/sms বন্ধ থাকবে।"
            )

        # ---- টেলিগ্রাম
        self.api_id = _i("API_ID", 0)
        self.api_hash = _s("API_HASH")
        self.session_string = _s("SESSION_STRING")
        self.bot_token = _s("BOT_TOKEN")
        self.admin_ids = {
            int(x) for x in _s("ADMIN_IDS").replace(" ", "").split(",") if x.isdigit()
        }
        self.auto_signup = _b("AUTO_SIGNUP", False)
        self.send_interval = _f("SEND_INTERVAL", 1.0)

        # ---- সাপ্লায়ার
        self.supplier = _s("SUPPLIER", "manual").lower()  # manual | mock | http
        self.supplier_url = _s("SUPPLIER_URL")
        self.supplier_key = _s("SUPPLIER_KEY")
        self.supplier_timeout = _f("SUPPLIER_TIMEOUT", 40.0)

    @property
    def telegram_enabled(self) -> bool:
        if not (self.api_id and self.api_hash):
            return False
        return bool(self.bot_token or self.session_string)

    @property
    def userbot_mode(self) -> bool:
        return not self.bot_token


settings = Settings()
