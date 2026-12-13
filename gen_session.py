"""একবার চালিয়ে SESSION_STRING বানান (শুধু userbot মোডের জন্য)।

  pip install telethon
  python gen_session.py

ফোন নাম্বার ও টেলিগ্রামে আসা কোড চাইবে। শেষে যে লম্বা লেখা পাবেন সেটাই SESSION_STRING।
⚠ এটা আপনার টেলিগ্রাম অ্যাকাউন্টের পুরো চাবি। কাউকে দেবেন না, GitHub-এ তুলবেন না।
"""
from telethon.sessions import StringSession
from telethon.sync import TelegramClient

api_id = int(input("API_ID: ").strip())
api_hash = input("API_HASH: ").strip()
with TelegramClient(StringSession(), api_id, api_hash) as client:
    print("\n===== আপনার SESSION_STRING (নিচের লাইনটা কপি করুন) =====\n")
    print(client.session.save())
    print("\n==========================================================")
