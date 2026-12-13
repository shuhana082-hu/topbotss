"""প্রসেসের ভেতরের ছোট শেয়ার্ড স্টেট।"""
runner = None          # TelegramRunner (চালু থাকলে)
owner_id: int | None = None  # userbot মোডে নিজের টেলিগ্রাম ID


def bot_connected() -> bool:
    return bool(runner and runner.connected)
