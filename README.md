# Holland2Stay Housing Monitor & Auto-Booker

A Python script that monitors [Holland2Stay](https://holland2stay.com) for new rental listings and sends instant notifications. It can also **automatically book** listings by logging into your H2S account.

## Features

- **Real-time monitoring** — Polls the H2S API every few seconds for new listings
- **Multi-city support** — Watch Amsterdam, Utrecht, Rotterdam, Den Haag, and many more
- **Customizable filters** — Set maximum rent and minimum rent allowance thresholds
- **Instant notifications** — Telegram
- **Auto-booking** — Automatically navigates to new listings, clicks "Book", solves reCAPTCHA, and clicks "Continue to payment"
- **Auto CAPTCHA solving** — Integrates with 2Captcha service (~$0.003 per solve)
- **System health checks** — Sends morning (8 AM) and evening (8 PM) active notices
- **Error alerting** — Notifies you if errors exceed 10 per hour

## Requirements

- Python 3.10+
- Chromium browser (installed automatically by Playwright)

## Setup

### 1. Install dependencies

```bash
pip install -r requirements.txt
playwright install chromium
```

### 2. Configure `config.yaml`

Copy the example file and fill in your values:

```bash
cp config.example.yaml config.yaml
```

#### Holland2Stay Account (for auto-booking)

```yaml
h2s_account:
  email: "your_email@example.com"
  password: "your_password"
  auto_book: true
  captcha_wait_seconds: 60
```

Set `auto_book: false` if you only want notifications without auto-booking.

#### 2Captcha (for automatic CAPTCHA solving)

Sign up at [2captcha.com](https://2captcha.com), top up your balance, and copy your API key.

```yaml
captcha_solver:
  enabled: true
  api_key: "your_2captcha_api_key"
```

Set `enabled: false` to disable auto-solving (the browser will wait for you to solve it manually).

#### Telegram Notifications

1. Search for **@BotFather** in Telegram and send `/start`
2. Send `/newbot` and follow the prompts to create a bot (username must end with `_bot`)
3. BotFather will return a **token** — copy it to `config.yaml`:
   ```yaml
   telegram:
     token: "your_bot_token"
     chat_id: "your_chat_id"
   ```
4. To get your **chat_id**: open a conversation with your bot, send any message, then visit:
   ```
   https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates
   ```
   Find the `"chat": {"id": 123456789}` field — that number is your `chat_id`.

#### Scan Settings

```yaml
scan_settings:
  interval_seconds: 2       # How often to scan (in seconds)
  basic_rent_limit: 2000    # Max basic rent (EUR)
  allowance_threshold: 0    # Min rent allowance; 0 = all listings, 1+ = only with allowance
  timezone: "Europe/Amsterdam"
```

#### Cities

Enable or disable cities by commenting/uncommenting in `config.yaml`:

```yaml
cities:
  "24": "Amsterdam"
  "27": "Utrecht"
  "25": "Rotterdam"
  # "320": "Arnhem"       # commented out = not monitored
```

### 3. Test notifications

```bash
python Notifier.py
```

### 4. Test auto-booking (optional)

```bash
python test_booking.py
```

This opens a browser, logs in, and lets you test booking a specific listing URL.

## Running

### Option 1: Run locally

```bash
python H2S.py
```

The script will start scanning and send notifications (and auto-book if enabled) when new listings matching your filters appear.

### Option 2: Deploy on a Hetzner VPS (runs 24/7 remotely)

This is the recommended setup for continuous monitoring. A Hetzner CX22 (~€4/month) is more than sufficient.

## How It Works

1. **`H2S.py`** polls the Holland2Stay GraphQL API every few seconds for available listings
2. New listings matching your rent/allowance filters trigger **notifications** via Telegram
3. If auto-booking is enabled, **`BookingBot.py`** launches a Chromium browser via Playwright:
   - Logs into your H2S account (session persists in `browser_data/`)
   - Navigates to the listing page and clicks "Book"
   - Sends the reCAPTCHA to **2Captcha** for automatic solving
   - Injects the solved token and clicks **"Continue to payment"**
4. You receive a success/failure notification for each booking attempt

## Acknowledgments

Based on [h2s_housing](https://github.com/CalebChen768/h2s_housing) by [CalebChen768](https://github.com/CalebChen768). Auto-booking and CAPTCHA solving features added by [IrisQu815](https://github.com/IrisQu815).
