"""
Manual test script for BookingBot.

Run with:
    python test_booking.py

Opens a browser, logs in, optionally starts CAPTCHA pre-warming,
and lets you test the full booking flow on a specific listing URL.
"""

import os
import sys
import time
import logging
import yaml
from datetime import time as dtime
from BookingBot import BookingBot, CaptchaSolver

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)

config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.yaml")
with open(config_path, "r", encoding="utf-8") as f:
    config = yaml.safe_load(f)

h2s_cfg = config.get("h2s_account", {})
captcha_cfg = config.get("captcha_solver", {})
prewarm_cfg = config.get("prewarm_schedule", {})

# Set up CAPTCHA solver
solver = None
if captcha_cfg.get("enabled") and captcha_cfg.get("api_key"):
    solver = CaptchaSolver(api_key=captcha_cfg["api_key"])
    print("2Captcha auto-solver enabled.")
else:
    print("No CAPTCHA solver configured -- will wait for manual solve.")

# Start bot
bot = BookingBot(
    email=h2s_cfg.get("email", ""),
    password=h2s_cfg.get("password", ""),
    headless=False,
    captcha_wait_seconds=h2s_cfg.get("captcha_wait_seconds", 120),
    captcha_solver=solver,
)
bot.start()

# Step 1: Login
print("\n" + "=" * 50)
print("STEP 1: LOG IN")
print("A browser window will open. Log in to Holland2Stay.")
print("Your session will be saved for future runs.")
print("=" * 50 + "\n")

if not bot.login():
    print("Login failed or timed out.")
    bot.stop()
    sys.exit(1)

print("\nLogin successful.\n")

# Step 2: CAPTCHA pre-warming
def _parse_time(val, default_h, default_m):
    if isinstance(val, int):
        return val // 60, val % 60
    if isinstance(val, str) and ":" in val:
        h, m = val.split(":")
        return int(h), int(m)
    return default_h, default_m

tz_str = prewarm_cfg.get("timezone", "Europe/Amsterdam")
sh, sm = _parse_time(prewarm_cfg.get("start", "07:50"), 7, 50)
eh, em = _parse_time(prewarm_cfg.get("end", "18:10"), 18, 10)
sched_start = dtime(sh, sm)
sched_end = dtime(eh, em)
sitekey = captcha_cfg.get("sitekey")

print("=" * 50)
print("STEP 2: CAPTCHA PRE-WARMING")
if sitekey:
    print(f"Sitekey: {sitekey[:20]}...")
    print(f"Schedule: {sched_start.strftime('%H:%M')}-{sched_end.strftime('%H:%M')} {tz_str}")
    print(f"Cost: ~$0.003 per token, refreshed every ~80s (~$0.12/hr)")
else:
    print("No sitekey configured yet.")
    print("Pre-warming will auto-start after the first booking discovers the sitekey.")
print("=" * 50 + "\n")

bot.start_captcha_prewarming(
    sitekey=sitekey,
    schedule_start=sched_start,
    schedule_end=sched_end,
    schedule_tz=tz_str,
)

if solver and sitekey:
    print("Waiting for first pre-warmed token...")
    for _ in range(40):  # up to ~120s
        time.sleep(3)
        with solver._warm_lock:
            if solver._warm_token:
                print("First pre-warmed token is ready!\n")
                break
    else:
        print("First token not ready yet, but booking will fall back to on-demand.\n")

# Step 3: Test booking
print("=" * 50)
print("STEP 3: TEST BOOKING")
if sitekey:
    print("Book -> Date -> CAPTCHA (instant!) -> Payment -> Place order")
else:
    print("Book -> Date -> CAPTCHA (on-demand, ~30-90s) -> Payment -> Place order")
print("=" * 50 + "\n")

test_url = input("Enter a listing URL to test (or Enter to skip): ").strip()
if test_url:
    success = bot.book(test_url)
    if success:
        print("\nBooking flow completed. Check the browser to complete payment.")
    else:
        print("\nBooking flow failed. Check logs above.")

input("\nPress Enter to close browser...")
bot.stop()
