import os
import time
import random
import logging
import warnings
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo
from collections import defaultdict

import yaml
from curl_cffi import requests as cfreq

from Notifier import Notifier
from BookingBot import BookingBot, CaptchaSolver

warnings.filterwarnings("ignore", message="Unverified HTTPS request")

# Custom exception for IP blocks (429/403)
class IPBlockedError(Exception):
    pass

# Initialize notifier
notifier = Notifier()

# Error tracking
error_counter = defaultdict(int)
error_alert_sent = {}

# Logging setup
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()]
)

# Load config
def load_config():
    config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.yaml")
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)

def get_city_map(config):
    return config.get("cities", {})

def get_scan_settings(config):
    scan_cfg = config.get("scan_settings", {})
    return {
        "interval_seconds": scan_cfg.get("interval_seconds", 2),
        "basic_rent_limit": scan_cfg.get("basic_rent_limit", 2000),
        "allowance_threshold": scan_cfg.get("allowance_threshold", 1),
        "exclude_students_only": scan_cfg.get("exclude_students_only", False),
        "excluded_buildings": [s.lower() for s in scan_cfg.get("excluded_buildings", [])],
        "timezone": scan_cfg.get("timezone", "Europe/Amsterdam")
    }

# Initialize config
config = load_config()
city_map = get_city_map(config)
scan_settings = get_scan_settings(config)

BASIC_RENT_LIMIT = scan_settings.get("basic_rent_limit")
RENT_ALLOWANCE = scan_settings.get("allowance_threshold")
EXCLUDE_STUDENTS = scan_settings.get("exclude_students_only", False)
EXCLUDED_BUILDINGS = scan_settings.get("excluded_buildings", [])
TIME_INTERVAL = scan_settings.get("interval_seconds")
TIME_ZONE = scan_settings.get("timezone")
timezone = ZoneInfo(TIME_ZONE)

# Initialize CAPTCHA solver
captcha_solver = None
captcha_cfg = config.get("captcha_solver", {})
if captcha_cfg.get("enabled") and captcha_cfg.get("api_key"):
    captcha_solver = CaptchaSolver(api_key=captcha_cfg["api_key"])
    logging.info("✅ 2Captcha auto-solver enabled")
else:
    logging.info("ℹ️ No CAPTCHA solver configured (set captcha_solver in config.yaml to enable)")

# Initialize auto-booking bot
booking_bot = None
h2s_cfg = config.get("h2s_account", {})
auto_book_enabled = h2s_cfg.get("auto_book", False)
if auto_book_enabled:
    captcha_wait = h2s_cfg.get("captcha_wait_seconds", 120)
    booking_bot = BookingBot(
        email=h2s_cfg.get("email", ""),
        password=h2s_cfg.get("password", ""),
        headless=False,
        captcha_wait_seconds=captcha_wait,
        captcha_solver=captcha_solver,
    )
    booking_bot.start()
    # Login: reuses saved session, or waits for you to log in manually in the browser
    if booking_bot.login():
        logging.info("✅ Auto-booking bot initialized and logged in")
        # Start pre-warming CAPTCHA tokens so they're ready instantly when a listing appears
        sitekey = captcha_cfg.get("sitekey") if captcha_cfg else None
        prewarm_cfg = config.get("prewarm_schedule", {})
        pw_tz = prewarm_cfg.get("timezone", "Europe/Amsterdam")

        def _parse_time(val, default_h, default_m):
            """Parse time from config (handles both '07:50' string and 470 sexagesimal int)."""
            if isinstance(val, int):
                return val // 60, val % 60
            if isinstance(val, str) and ":" in val:
                h, m = val.split(":")
                return int(h), int(m)
            return default_h, default_m

        pw_start_h, pw_start_m = _parse_time(prewarm_cfg.get("start", "07:50"), 7, 50)
        pw_end_h, pw_end_m = _parse_time(prewarm_cfg.get("end", "18:10"), 18, 10)

        booking_bot.start_captcha_prewarming(
            sitekey=sitekey,
            schedule_start=dtime(pw_start_h, pw_start_m),
            schedule_end=dtime(pw_end_h, pw_end_m),
            schedule_tz=pw_tz,
        )
    else:
        logging.error("❌ Auto-booking bot login failed — booking will be disabled")
        booking_bot = None
else:
    logging.info("ℹ️ Auto-booking not enabled (set h2s_account.auto_book: true in config.yaml to enable)")

# State variables
existing_data = []
sent_morning = False
sent_evening = False
last_check_date = datetime.now(timezone).date()

# Active status notifications
def check_and_send_active_notice():
    global sent_morning, sent_evening, last_check_date
    now = datetime.now(timezone)

    if now.date() != last_check_date:
        sent_morning = False
        sent_evening = False
        last_check_date = now.date()

    current_time = now.time()

    if dtime(8, 0) <= current_time < dtime(8, 10) and not sent_morning:
        notifier.send_all(
            title="🌅 Morning System Active Notice",
            long_content="System is still running (8:00 AM)",
            short_content="System active (8AM)",
            url="https://holland2stay.com",
            send_telegram=True
        )
        sent_morning = True
        logging.info("✅ Sent morning active notice")

    if dtime(20, 0) <= current_time < dtime(20, 10) and not sent_evening:
        notifier.send_all(
            title="🌆 Evening System Active Notice",
            long_content="System is still running (8:00 PM)",
            short_content="System active (8PM)",
            url="https://holland2stay.com",
            send_telegram=True
        )
        sent_evening = True
        logging.info("✅ Sent evening active notice")

def fetch_all_listings():
    url = "https://api.holland2stay.com/graphql/"
    headers = {
        "Content-Type": "application/json",
        "Origin": "https://holland2stay.com",
        "Referer": "https://holland2stay.com/",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
    }

    payload = {
        "operationName": "GetCategories",
        "variables": {
            "currentPage": 1,
            "id": "Nw==",
            "filters": {
                "available_to_book": {"eq": "179"},
                "category_uid": {"eq": "Nw=="}
            },
            "pageSize": 200,
            "sort": {"available_startdate": "ASC"}
        },
        "query": """query GetCategories($id: String!, $pageSize: Int!, $currentPage: Int!, $filters: ProductAttributeFilterInput!, $sort: ProductAttributeSortInput) {
            categories(filters: {category_uid: {in: [$id]}}) {
                items {
                    uid
                    ...CategoryFragment
                    __typename
                }
                __typename
            }
            products(
                pageSize: $pageSize,
                currentPage: $currentPage,
                filter: $filters,
                sort: $sort
            ) {
                ...ProductsFragment
                __typename
            }
        }
        fragment CategoryFragment on CategoryTree {
            uid
            meta_title
            meta_keywords
            meta_description
            __typename
        }
        fragment ProductsFragment on Products {
            items {
                name
                city
                url_key
                offer_text
                offer_text_two
                allowance_price
                next_contract_startdate
                basic_rent
                price_range {
                    minimum_price {
                        regular_price {
                            value
                            currency
                        }
                    }
                }
                __typename
            }
            __typename
        }"""
    }

    response = cfreq.post(url, json=payload, headers=headers,
                          impersonate="chrome120", verify=False)

    if response.status_code in (429, 403) or not response.text.strip():
        raise IPBlockedError(f"API returned HTTP {response.status_code} — IP likely blocked")
    if response.status_code != 200:
        raise Exception(f"API returned HTTP {response.status_code}")

    result = response.json()
    if "errors" in result:
        raise Exception(f"API error: {result['errors']}")
    return result

# Data filtering
def extract_useful_info(item):
    return {
        "url_key": item.get("url_key"),
        "allowance_price": item.get("allowance_price"),
        "next_contract_startdate": item.get("next_contract_startdate").split(" ")[0],
        "basic_rent": item.get("basic_rent"),
        "offer_text": item.get("offer_text", ""),
        "offer_text_two": item.get("offer_text_two", ""),
        "regular_price": (
            item.get("price_range", {})
                .get("minimum_price", {})
                .get("regular_price", {})
                .get("value")
        )
    }

def filter_items(item, rent_limit=None, allowance_limit=None, exclude_students=False, excluded_buildings=None):
    try:
        if rent_limit is not None and (item.get("basic_rent") is None or float(item.get("basic_rent")) >= rent_limit):
            return False
        if allowance_limit is not None and (item.get("allowance_price") is None or float(item.get("allowance_price")) < allowance_limit):
            return False
        if exclude_students:
            offer = (item.get("offer_text") or "") + " " + (item.get("offer_text_two") or "")
            if "student" in offer.lower():
                return False
        if excluded_buildings:
            url_key = (item.get("url_key") or "").lower()
            if any(url_key.startswith(prefix) for prefix in excluded_buildings):
                return False
    except ValueError:
        return False
    return True

# Main scan — single API call, filter in Python
def job():
    json_data = fetch_all_listings()
    items = json_data["data"]["products"]["items"]
    for item in items:
        # Only process cities we care about
        item_city = str(item.get("city", ""))
        if item_city not in city_map:
            continue

        useful_info = extract_useful_info(item)
        if filter_items(useful_info, BASIC_RENT_LIMIT, RENT_ALLOWANCE, EXCLUDE_STUDENTS, EXCLUDED_BUILDINGS) and useful_info['url_key'] not in existing_data:
            city_name = city_map[item_city]
            print(f"New listing found: {item['name']}")
            room_url = f"https://holland2stay.com/residences/{useful_info['url_key']}.html"
            notifier.send_all(
                title=f"{city_name} -- {item['name']}",
                long_content=f"City: {city_name}\nName: {item['name']}\nURL: {room_url}\nBasic Rent: {useful_info['basic_rent']}\nAllowance Price: {useful_info['allowance_price']}\nTotal Price: {useful_info['regular_price']}\nNext Contract Start Date: {useful_info['next_contract_startdate']}",
                short_content=f"Basic Rent: {useful_info['basic_rent']} Allowance: {useful_info['allowance_price']} Total: {useful_info['regular_price']}",
                url=room_url,
                send_telegram=True
            )

            # Auto-booking (full flow: Book → Date → CAPTCHA → Payment → Place order)
            if booking_bot:
                logging.info(f"🤖 Attempting auto-booking: {item['name']}")
                try:
                    success = booking_bot.book(room_url)
                    if success:
                        logging.info(f"🎉 Order placed for: {item['name']}")
                        notifier.send_all(
                            title=f"🎉 Order Placed -- {item['name']}",
                            long_content=(
                                f"Order has been placed! Please check the browser to complete payment.\n\n"
                                f"City: {city_name}\n"
                                f"Name: {item['name']}\n"
                                f"URL: {room_url}\n"
                                f"Basic Rent: {useful_info['basic_rent']}\n"
                                f"Allowance Price: {useful_info['allowance_price']}\n"
                                f"Total Price: {useful_info['regular_price']}\n\n"
                                f"Please complete payment in the browser if you want to proceed!"
                            ),
                            short_content=f"Order placed: {item['name']} — check browser to pay!",
                            url=room_url,
                            send_telegram=True,
                        )
                    else:
                        logging.warning(f"❌ Auto-booking failed: {item['name']}")
                        notifier.send_all(
                            title=f"❌ Booking Failed -- {item['name']}",
                            long_content=(
                                f"Auto-booking was unsuccessful, please book manually!\n"
                                f"URL: {room_url}\n"
                                f"Basic Rent: {useful_info['basic_rent']}\n"
                                f"Total Price: {useful_info['regular_price']}"
                            ),
                            short_content=f"Booking failed: {item['name']} — book manually!",
                            url=room_url,
                            send_telegram=True,
                        )
                except Exception as e:
                    logging.error(f"Booking error: {e}")

        existing_data.append(useful_info['url_key'])

# Startup
if __name__ == "__main__":
    notifier.send_all(
        title="🔔 System Startup Notice",
        long_content="System has started and is now running",
        short_content="System started",
        url="https://holland2stay.com",
        send_telegram=True
    )

    count = 0
    consecutive_errors = 0
    consecutive_blocks = 0
    while True:
        try:
            check_and_send_active_notice()
            if count % 50 == 0:
                logging.info(f"Scraping task @ {datetime.now(timezone).strftime('%Y-%m-%d %H:%M:%S')}")
            job()
            consecutive_errors = 0  # Reset on success
            consecutive_blocks = 0
        except IPBlockedError as e:
            consecutive_blocks += 1
            consecutive_errors += 1
            logging.error(f"IP Blocked: {e} (consecutive blocks: {consecutive_blocks})")

            if consecutive_blocks >= 3:
                notifier.send_all(
                    title="🛑 IP BLOCKED — Bot retrying",
                    long_content=f"IP appears blocked ({consecutive_blocks} consecutive 429/403 responses).\nBot will keep retrying with backoff. Consider changing server IP.",
                    send_telegram=True
                )
                logging.warning("IP blocked alert sent — continuing with backoff.")

            # Wait before retrying
            backoff = min(300, TIME_INTERVAL * (2 ** min(consecutive_blocks, 5)))
            logging.info(f"IP block backoff {backoff:.0f}s (attempt {consecutive_blocks}/3)...")
            time.sleep(backoff)
            count += 1
            continue

        except Exception as e:
            consecutive_errors += 1
            logging.error(f"Error: {e}")

            now = datetime.now(timezone)
            hour_key = now.strftime('%Y-%m-%d %H')
            error_counter[hour_key] += 1

            if error_counter[hour_key] > 10 and not error_alert_sent.get(hour_key, False):
                notifier.send_all(
                    title="🚨 API Error -- IP may be blocked",
                    long_content=f"API has returned {error_counter[hour_key]} errors this hour.\nIP may be blocked. System will keep retrying with backoff.",
                    send_telegram=True
                )
                logging.warning(f"⚠️ Error alert sent ({hour_key} error count: {error_counter[hour_key]})")
                error_alert_sent[hour_key] = True

            # Exponential backoff: wait longer on consecutive errors (max 5 min)
            if consecutive_errors >= 3:
                backoff = min(300, TIME_INTERVAL * (2 ** min(consecutive_errors - 2, 5)))
                logging.info(f"Backing off {backoff:.0f}s after {consecutive_errors} consecutive errors...")
                time.sleep(backoff)
                count += 1
                continue

        count += 1
        # Normal interval with random jitter (±30%) to look human
        jitter = TIME_INTERVAL * random.uniform(0.7, 1.3)
        time.sleep(jitter)
