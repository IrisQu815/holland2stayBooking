import os
import time
import logging
import threading
import warnings
import requests
import yaml
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright, Browser, Page, BrowserContext

warnings.filterwarnings("ignore", message="Unverified HTTPS request")

logger = logging.getLogger("BookingBot")

_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.yaml")


class CaptchaSolver:
    """
    Auto-solve reCAPTCHA v2 using the 2Captcha service.
    """

    API_IN = "https://2captcha.com/in.php"
    API_RES = "https://2captcha.com/res.php"
    TOKEN_LIFETIME = 110 
    REFRESH_INTERVAL = 80

    def __init__(self, api_key: str):
        self.api_key = api_key
        # Pre-warmed token state
        self._warm_token = None
        self._warm_token_time = 0
        self._warm_sitekey = None
        self._warm_page_url = None
        self._warming = False
        self._warm_thread = None
        self._warm_lock = threading.Lock()
        # Schedule (None = always on)
        self._schedule_start = None  # e.g. dtime(7, 50)
        self._schedule_end = None    # e.g. dtime(18, 10)
        self._schedule_tz = ZoneInfo("Europe/Amsterdam")

    def solve_recaptcha_v2(self, site_key: str, page_url: str, timeout: int = 120) -> str | None:
        """
        Submit a reCAPTCHA v2 to 2Captcha and wait for the solution token.
        Returns the g-recaptcha-response token string, or None on failure.
        """
        try:
            logger.info(f"Submitting reCAPTCHA to 2Captcha (sitekey: {site_key[:20]}...)")
            resp = requests.post(self.API_IN, data={
                "key": self.api_key,
                "method": "userrecaptcha",
                "googlekey": site_key,
                "pageurl": page_url,
                "json": 1,
            }, timeout=30, verify=False)
            data = resp.json()

            if data.get("status") != 1:
                logger.error(f"2Captcha submit failed: {data.get('request')}")
                return None

            captcha_id = data["request"]
            logger.info(f"CAPTCHA submitted (ID: {captcha_id}). Waiting for solution...")

            start_time = time.time()
            time.sleep(10)

            while time.time() - start_time < timeout:
                try:
                    result = requests.get(self.API_RES, params={
                        "key": self.api_key,
                        "action": "get",
                        "id": captcha_id,
                        "json": 1,
                    }, timeout=30, verify=False).json()
                except Exception:
                    time.sleep(3)
                    continue

                if result.get("status") == 1:
                    elapsed = int(time.time() - start_time)
                    logger.info(f"CAPTCHA solved in {elapsed}s")
                    return result["request"]
                elif result.get("request") == "CAPCHA_NOT_READY":
                    time.sleep(3)
                else:
                    logger.error(f"2Captcha error: {result.get('request')}")
                    return None

            logger.error(f"2Captcha timed out after {timeout}s")
            return None

        except Exception as e:
            logger.error(f"2Captcha exception: {e}")
            return None

    def start_prewarming(self, site_key: str, page_url: str,
                         schedule_start: dtime | None = None,
                         schedule_end: dtime | None = None,
                         schedule_tz: str = "Europe/Amsterdam"):
        """
        Start pre-solving CAPTCHAs in the background so a fresh token
        is always ready during the scheduled window.

        Args:
            site_key: reCAPTCHA site key (constant for Holland2Stay).
            page_url: Any Holland2Stay page URL.
            schedule_start: Start time (e.g. dtime(7, 50)). None = always on.
            schedule_end: End time (e.g. dtime(18, 10)). None = always on.
            schedule_tz: Timezone for the schedule (default: Europe/Amsterdam).
        """
        self._warm_sitekey = site_key
        self._warm_page_url = page_url
        self._schedule_start = schedule_start
        self._schedule_end = schedule_end
        self._schedule_tz = ZoneInfo(schedule_tz)
        self._warming = True
        self._warm_thread = threading.Thread(target=self._prewarm_loop, daemon=True)
        self._warm_thread.start()

        if schedule_start and schedule_end:
            logger.info(f"CAPTCHA pre-warming started "
                        f"(schedule: {schedule_start.strftime('%H:%M')}-{schedule_end.strftime('%H:%M')} {schedule_tz}, "
                        f"refresh every {self.REFRESH_INTERVAL}s)")
        else:
            logger.info(f"CAPTCHA pre-warming started (always on, refresh every {self.REFRESH_INTERVAL}s)")

    def stop_prewarming(self):
        """Stop the pre-warming background thread."""
        self._warming = False
        if self._warm_thread:
            self._warm_thread.join(timeout=5)
        logger.info("CAPTCHA pre-warming stopped.")

    def get_prewarmed_token(self) -> str | None:
        """
        Get a pre-warmed token if one is available and fresh (< TOKEN_LIFETIME old).
        Returns the token or None if expired/unavailable.
        """
        with self._warm_lock:
            if self._warm_token and (time.time() - self._warm_token_time) < self.TOKEN_LIFETIME:
                token = self._warm_token
                age = int(time.time() - self._warm_token_time)
                self._warm_token = None  # Consume it
                logger.info(f"Using pre-warmed CAPTCHA token (age: {age}s)")
                return token
            return None

    def _is_within_schedule(self) -> bool:
        """Check if current time is within the pre-warming schedule."""
        if self._schedule_start is None or self._schedule_end is None:
            return True  # No schedule = always on
        now = datetime.now(self._schedule_tz).time()
        if self._schedule_start <= self._schedule_end:
            return self._schedule_start <= now <= self._schedule_end
        else:
            # Handles overnight schedules (e.g. 22:00 - 06:00)
            return now >= self._schedule_start or now <= self._schedule_end

    def _prewarm_loop(self):
        """Background loop: continuously solve CAPTCHAs to keep a fresh token ready."""
        while self._warming:
            # Check schedule
            if not self._is_within_schedule():
                now_str = datetime.now(self._schedule_tz).strftime('%H:%M')
                sched_str = (f"{self._schedule_start.strftime('%H:%M')}-"
                             f"{self._schedule_end.strftime('%H:%M')}")
                logger.debug(f"Pre-warming paused (current: {now_str}, schedule: {sched_str})")
                # Discard any stale token
                with self._warm_lock:
                    self._warm_token = None
                # Sleep 60s then check again
                for _ in range(60):
                    if not self._warming:
                        return
                    time.sleep(1)
                continue

            try:
                token = self.solve_recaptcha_v2(
                    site_key=self._warm_sitekey,
                    page_url=self._warm_page_url,
                    timeout=120,
                )
                if token:
                    with self._warm_lock:
                        self._warm_token = token
                        self._warm_token_time = time.time()
                    logger.info("Pre-warmed CAPTCHA token ready.")
                else:
                    logger.warning("Pre-warm solve failed, retrying in 10s...")
                    time.sleep(10)
                    continue
            except Exception as e:
                logger.error(f"Pre-warm error: {e}")
                time.sleep(10)
                continue

            # Wait before solving the next one (sleep in 1s increments for quick shutdown)
            for _ in range(self.REFRESH_INTERVAL):
                if not self._warming:
                    return
                time.sleep(1)


class BookingBot:
    """
    Browser automation bot for Holland2Stay.
    """

    def __init__(
        self,
        email: str,
        password: str,
        headless: bool = False,
        captcha_wait_seconds: int = 120,
        captcha_solver: CaptchaSolver | None = None,
    ):
        self.email = email
        self.password = password
        self.headless = headless
        self.captcha_wait_seconds = captcha_wait_seconds
        self.captcha_solver = captcha_solver
        self.playwright = None
        self.browser: Browser = None
        self.context: BrowserContext = None
        self.page: Page = None
        self._logged_in = False
        self._cached_sitekey = None
        self._browser_data_dir = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "browser_data"
        )

    def start(self):
        """Launch browser with a persistent context (keeps cookies/session)."""
        self.playwright = sync_playwright().start()
        self.context = self.playwright.chromium.launch_persistent_context(
            user_data_dir=self._browser_data_dir,
            headless=self.headless,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            viewport={"width": 1280, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
        )
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()

        # Hide automation flag from reCAPTCHA
        self.page.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
        )

        mode = "2Captcha (pre-warmed)" if self.captcha_solver else "manual"
        logger.info(f"Browser started (CAPTCHA mode: {mode})")

    def _check_logged_in(self) -> bool:
        """Check if we're logged in by looking for 'Create account' text."""
        try:
            create_account = self.page.locator('text="Create account"')
            login_text = self.page.locator('text="Log in"')
            if create_account.is_visible(timeout=3000) and login_text.count() > 0:
                return False
            return True
        except Exception:
            return False

    def _detect_signin_modal(self) -> bool:
        """Check if the sign-in modal is visible on the current page."""
        try:
            # The H2S sign-in modal has "Good to see you!" heading and a Sign In button
            signin_btn = self.page.locator('button:has-text("Sign In"), input[type="submit"][value*="Sign" i]')
            email_field = self.page.locator('input[placeholder*="email" i], input[type="email"]')
            return signin_btn.first.is_visible(timeout=1000) and email_field.first.is_visible(timeout=500)
        except Exception:
            return False

    def _auto_login_in_modal(self) -> bool:
        """Fill in the sign-in modal with stored credentials and submit."""
        try:
            logger.info("Sign-in modal detected — logging in automatically...")

            # Fill email
            email_field = self.page.locator(
                'input[placeholder*="email" i], input[type="email"]'
            ).first
            email_field.click()
            email_field.fill(self.email)
            self.page.wait_for_timeout(300)

            # Fill password
            pwd_field = self.page.locator(
                'input[placeholder*="password" i], input[type="password"]'
            ).first
            pwd_field.click()
            pwd_field.fill(self.password)
            self.page.wait_for_timeout(300)

            # Click Sign In
            signin_btn = self.page.locator(
                'button:has-text("Sign In")'
            ).first
            signin_btn.click()
            logger.info("Clicked Sign In button.")

            # Wait for modal to close / page to update
            self.page.wait_for_timeout(4000)

            # Verify login succeeded (modal should be gone)
            if not self._detect_signin_modal():
                logger.info("Auto-login successful.")
                self._logged_in = True
                return True
            else:
                logger.error("Sign-in modal still visible after login attempt.")
                return False
        except Exception as e:
            logger.error(f"Auto-login failed: {e}")
            return False

    def login(self, timeout_seconds: int = 300) -> bool:
        """Ensure we're logged in. Reuses persistent session or waits for manual login."""
        if self._logged_in:
            return True
        try:
            logger.info("Navigating to Holland2Stay...")
            self.page.goto(
                "https://www.holland2stay.com/residences#",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            self.page.wait_for_timeout(3000)
            if self._check_logged_in():
                logger.info("Already logged in (session restored).")
                self._logged_in = True
                return True
            if self._auto_login_in_modal():
                return True

            logger.info(
                f"Please log in manually in the browser window:\n"
                f"   1. Click the profile icon (top right)\n"
                f"   2. Click 'Log in'\n"
                f"   3. Enter credentials and click 'Sign In'\n"
                f"   Waiting up to {timeout_seconds}s..."
            )
            start = time.time()
            while time.time() - start < timeout_seconds:
                time.sleep(3)
                try:
                    if not self.page.locator('text="Create account"').is_visible(timeout=1000):
                        logger.info("Login detected. Session saved.")
                        self._logged_in = True
                        return True
                except Exception:
                    continue
            logger.error(f"Login timed out after {timeout_seconds}s.")
            return False
        except Exception as e:
            logger.error(f"Login error: {e}")
            return False

    def _extract_recaptcha_sitekey(self) -> str | None:
        """Extract the reCAPTCHA site key from the current page."""
        try:
            sitekey = self.page.evaluate("""
                () => {
                    const el = document.querySelector('.g-recaptcha[data-sitekey]')
                           || document.querySelector('[data-sitekey]');
                    if (el) return el.getAttribute('data-sitekey');
                    const iframe = document.querySelector('iframe[src*="recaptcha"]');
                    if (iframe) {
                        const m = iframe.src.match(/[?&]k=([^&]+)/);
                        if (m) return m[1];
                    }
                    return null;
                }
            """)
            if sitekey:
                logger.info(f"Found reCAPTCHA sitekey: {sitekey[:20]}...")
            return sitekey
        except Exception as e:
            logger.error(f"Failed to extract sitekey: {e}")
            return None

    def _save_sitekey_to_config(self, sitekey: str):
        """Save a discovered sitekey to config.yaml so it's available on next startup."""
        try:
            with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
                config = yaml.safe_load(f) or {}
            captcha_cfg = config.get("captcha_solver", {})
            if captcha_cfg.get("sitekey") == sitekey:
                return  # Already saved
            captcha_cfg["sitekey"] = sitekey
            config["captcha_solver"] = captcha_cfg
            with open(_CONFIG_PATH, "w", encoding="utf-8") as f:
                yaml.dump(config, f, default_flow_style=False, allow_unicode=True)
            logger.info(f"Sitekey saved to config.yaml for future runs.")
        except Exception as e:
            logger.warning(f"Could not save sitekey to config.yaml: {e}")

    def _inject_captcha_token(self, token: str) -> bool:
        """Inject the solved CAPTCHA token into the page and trigger the callback."""
        try:
            self.page.evaluate(f"""
                (token) => {{
                    // Fill response textarea(s)
                    const ta = document.getElementById('g-recaptcha-response');
                    if (ta) {{ ta.value = token; ta.innerHTML = token; ta.style.display = 'block'; }}
                    document.querySelectorAll('[name="g-recaptcha-response"]').forEach(el => {{
                        el.value = token; el.innerHTML = token;
                    }});

                    // Trigger callback via grecaptcha internals
                    if (typeof ___grecaptcha_cfg !== 'undefined') {{
                        try {{
                            const clients = ___grecaptcha_cfg.clients;
                            for (const key in clients) {{
                                const findCb = (obj, d) => {{
                                    if (d > 5 || !obj) return null;
                                    for (const k in obj) {{
                                        if (typeof obj[k] === 'function' && k === 'callback') return obj[k];
                                        if (typeof obj[k] === 'object') {{
                                            const f = findCb(obj[k], d + 1);
                                            if (f) return f;
                                        }}
                                    }}
                                    return null;
                                }};
                                const cb = findCb(clients[key], 0);
                                if (cb) {{ cb(token); return; }}
                            }}
                        }} catch(e) {{}}
                    }}

                    // Fallback: data-callback attribute
                    const el = document.querySelector('.g-recaptcha[data-callback]');
                    if (el) {{
                        const fn = el.getAttribute('data-callback');
                        if (window[fn]) window[fn](token);
                    }}
                }}
            """, token)
            logger.info("CAPTCHA token injected.")
            return True
        except Exception as e:
            logger.error(f"Failed to inject CAPTCHA token: {e}")
            return False

    def _solve_captcha_in_background(self, sitekey: str, page_url: str, result: dict):
        """Background thread: submit to 2Captcha and store the token in result['token']."""
        try:
            result["token"] = self.captcha_solver.solve_recaptcha_v2(
                site_key=sitekey, page_url=page_url, timeout=self.captcha_wait_seconds,
            )
        except Exception as e:
            logger.error(f"Background CAPTCHA solve error: {e}")
            result["token"] = None

    def start_captcha_prewarming(
        self,
        sitekey: str | None = None,
        schedule_start: dtime | None = dtime(7, 50),
        schedule_end: dtime | None = dtime(18, 10),
        schedule_tz: str = "Europe/Amsterdam",
    ):
        """
        Start pre-warming CAPTCHA tokens in the background.

        Args:
            sitekey: reCAPTCHA sitekey. Set once in config.yaml (see instructions).
            schedule_start: Pre-warm from this time (default 7:50 NL time).
            schedule_end: Pre-warm until this time (default 18:10 NL time).
            schedule_tz: Timezone (default Europe/Amsterdam).
        """
        if not self.captcha_solver:
            return

        if not sitekey:
            logger.info("No sitekey configured — pre-warming will auto-start after the first booking.")
            # Store schedule params so we can start pre-warming later when sitekey is discovered
            self._pending_prewarm_schedule = {
                "schedule_start": schedule_start,
                "schedule_end": schedule_end,
                "schedule_tz": schedule_tz,
            }
            return

        self._cached_sitekey = sitekey
        self.captcha_solver.start_prewarming(
            site_key=sitekey,
            page_url="https://www.holland2stay.com/residences",
            schedule_start=schedule_start,
            schedule_end=schedule_end,
            schedule_tz=schedule_tz,
        )

    def _maybe_start_prewarming_with_sitekey(self, sitekey: str):
        """
        Called when a sitekey is discovered during booking.
        Saves it to config.yaml and starts pre-warming if it wasn't running yet.
        """
        self._cached_sitekey = sitekey
        self._save_sitekey_to_config(sitekey)

        # Start pre-warming if it was pending (no sitekey at startup)
        if (self.captcha_solver
                and not self.captcha_solver._warming
                and hasattr(self, '_pending_prewarm_schedule')):
            params = self._pending_prewarm_schedule
            logger.info("Sitekey discovered! Starting pre-warming now.")
            self.captcha_solver.start_prewarming(
                site_key=sitekey,
                page_url="https://www.holland2stay.com/residences",
                **params,
            )

    def _select_date_in_modal(self) -> bool:
        """Click the date field in the booking modal and select the first available date."""
        date_selectors = [
            'input[placeholder*="DD"]', 'input[placeholder*="MM"]',
            'input[placeholder*="YYYY"]', 'input[type="text"][placeholder*="/"]',
            '.date-picker input', '[class*="date"] input',
        ]
        date_field_clicked = False
        for sel in date_selectors:
            try:
                field = self.page.locator(sel).first
                if field.is_visible(timeout=2000):
                    field.click()
                    date_field_clicked = True
                    logger.info("Clicked date input field.")
                    break
            except Exception:
                continue

        if not date_field_clicked:
            try:
                icon = self.page.locator(
                    '[class*="calendar"] svg, [class*="date"] svg, '
                    'button[aria-label*="calendar"], button[aria-label*="date"]'
                ).first
                if icon.is_visible(timeout=1000):
                    icon.click()
                    date_field_clicked = True
                    logger.info("Clicked calendar icon.")
            except Exception:
                pass

        if not date_field_clicked:
            logger.error("Could not find date input field.")
            return False

        self.page.wait_for_timeout(600)

        day_selectors = [
            '.react-datepicker__day:not(.react-datepicker__day--disabled)'
            ':not(.react-datepicker__day--outside-month)',
            'button.MuiPickersDay-root:not(.Mui-disabled)',
            '[role="gridcell"] button:not([disabled])',
            'td[role="gridcell"]:not([aria-disabled="true"])',
            '.calendar-day:not(.disabled)',
            '[class*="day"]:not([class*="disabled"]):not([class*="outside"])',
        ]
        for sel in day_selectors:
            try:
                days = self.page.locator(sel)
                for i in range(days.count()):
                    text = days.nth(i).inner_text().strip()
                    if text.isdigit() and 1 <= int(text) <= 31:
                        days.nth(i).click()
                        logger.info(f"Selected date: {text}")
                        self.page.wait_for_timeout(300)
                        return True
            except Exception:
                continue

        # Fallback
        try:
            buttons = self.page.locator('button')
            for i in range(buttons.count()):
                btn = buttons.nth(i)
                try:
                    text = btn.inner_text(timeout=300).strip()
                except Exception:
                    continue
                if text.isdigit() and 1 <= int(text) <= 31:
                    if btn.get_attribute('disabled') is None and btn.get_attribute('aria-disabled') != 'true':
                        btn.click()
                        logger.info(f"Selected date: {text} (fallback)")
                        self.page.wait_for_timeout(300)
                        return True
        except Exception:
            pass

        logger.error("Could not find an available date.")
        return False

    def _handle_checkout(self) -> bool:
        """
        Complete the checkout page: select iDEAL 2, agree to terms,
        close T&C popup if any, and click 'Place order'.
        """
        logger.info("[Step 5/5] Completing checkout...")

        # Wait for checkout page to render (it may be a SPA navigation)
        self.page.wait_for_timeout(3000)

        # Debug: log page URL and title
        logger.info(f"  Checkout URL: {self.page.url}")
        try:
            title_text = self.page.locator("h1, h2, h3").first.text_content(timeout=2000)
            logger.info(f"  Page heading: {title_text}")
        except Exception:
            pass

        # ── Select iDEAL 2 ──
        logger.info("  Selecting iDEAL 2...")
        ideal_selectors = [
            # Click the radio input directly
            'input[type="radio"][value*="ideal" i]',
            'input[type="radio"][id*="ideal" i]',
            # Click label containing iDEAL 2
            'label:has-text("iDEAL 2")',
            'text="iDEAL 2"',
            'label:has-text("iDEAL")',
            # Click any parent container of the text
            ':has-text("iDEAL 2") >> input[type="radio"]',
            'div:has-text("iDEAL 2")',
        ]
        for sel in ideal_selectors:
            try:
                el = self.page.locator(sel).first
                if el.is_visible(timeout=2000):
                    el.click()
                    logger.info(f"  Selected iDEAL 2 via '{sel}'.")
                    break
            except Exception:
                continue
        else:
            logger.warning("  iDEAL 2 may already be selected.")

        self.page.wait_for_timeout(300)

        # Agree to terms
        logger.info("  Agreeing to terms...")

        # Scroll down to make checkbox visible
        self.page.evaluate("window.scrollBy(0, 500)")
        self.page.wait_for_timeout(500)

        terms_selectors = [
            'label:has-text("I agree with the General terms and conditions")',
            'label:has-text("I agree")',
            'input[type="checkbox"]',
            ':has-text("I agree") >> input[type="checkbox"]',
            'span:has-text("I agree")',
        ]
        for sel in terms_selectors:
            try:
                el = self.page.locator(sel).first
                if el.is_visible(timeout=2000):
                    el.click()
                    logger.info(f"  Clicked terms checkbox via '{sel}'.")
                    break
            except Exception:
                continue
        else:
            logger.warning("  Could not click terms checkbox.")
            try:
                screenshot_path = f"/home/h2s-housing/debug_terms_fail_{int(time.time())}.png"
                self.page.screenshot(path=screenshot_path)
                logger.info(f"  Saved debug screenshot: {screenshot_path}")
            except Exception as e:
                logger.warning(f"  Could not save screenshot: {e}")

        self.page.wait_for_timeout(800)

        # Close T&C popup if it appeared
        try:
            for sel in ['[class*="modal"] button[class*="close"]',
                        '[class*="modal"] [aria-label="Close"]',
                        'button:has-text("x")', 'button.close',
                        '[role="dialog"] button[aria-label="Close"]']:
                try:
                    btn = self.page.locator(sel).first
                    if btn.is_visible(timeout=500):
                        btn.click()
                        logger.info("  Closed T&C popup.")
                        break
                except Exception:
                    continue
            else:
                self.page.keyboard.press("Escape")
        except Exception:
            pass

        self.page.wait_for_timeout(500)

        # Place order
        logger.info("  Clicking 'Place order'...")

        # Scroll to bottom to make the button visible
        self.page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        self.page.wait_for_timeout(1000)

        for sel in ['button:has-text("Place order")', 'button:has-text("Place Order")',
                     'button:has-text("Bestelling plaatsen")', 'button[type="submit"]:has-text("Place")',
                     'button[type="submit"]', 'a:has-text("Place order")',
                     'button:has-text("Plaats bestelling")', 'text=/place order/i']:
            try:
                btn = self.page.locator(sel).first
                if btn.is_visible(timeout=3000):
                    btn.scroll_into_view_if_needed()
                    btn.click()
                    logger.info(f"  Clicked 'Place order' via '{sel}'.")
                    self.page.wait_for_timeout(2000)
                    logger.info(f"  Final page: {self.page.url}")
                    return True
            except Exception:
                continue

        logger.error("  'Place order' button not found.")
        try:
            screenshot_path = f"/home/h2s-housing/debug_placeorder_fail_{int(time.time())}.png"
            self.page.screenshot(path=screenshot_path)
            logger.info(f"  Saved debug screenshot: {screenshot_path}")
        except Exception as e:
            logger.warning(f"  Could not save screenshot: {e}")
        return False

    def book(self, url: str) -> bool:
        """
        Full booking flow (speed-optimized):

          1. Navigate to listing -> click 'Book'
          2. Select date from calendar
          3. Inject CAPTCHA token (pre-warmed or on-demand)
          4. Click 'Continue to payment'
          5. Checkout: iDEAL 2 -> agree to terms -> 'Place order'

        Returns True if the order was placed.
        """
        flow_start = time.time()

        try:
            if not self._logged_in and not self.login():
                logger.error("Cannot book -- not logged in.")
                return False

            # Step 1: Navigate and click 'Book'
            logger.info(f"[Step 1/5] Navigating to: {url}")
            self.page.goto(url, wait_until="domcontentloaded", timeout=60000)

            # Wait a bit for JS-rendered buttons to appear
            self.page.wait_for_timeout(3000)

            clicked = False
            book_selectors = [
                'button:has-text("Book")',
                'a:has-text("Book")',
                'button:has-text("BOOK")',
                'a:has-text("BOOK")',
                'button[class*="book" i]',
                'a[class*="book" i]',
                'input[type="submit"][value*="book" i]',
            ]
            for sel in book_selectors:
                try:
                    btn = self.page.locator(sel).first
                    if btn.is_visible(timeout=3000):
                        btn.click()
                        logger.info(f"Clicked 'Book' via selector '{sel}' ({time.time() - flow_start:.1f}s)")
                        clicked = True
                        break
                except Exception:
                    continue
            if not clicked:
                logger.error("'Book' button not found.")
                return False

            self.page.wait_for_timeout(3000)

            # Check if a sign-in modal appeared instead of booking modal
            if self._detect_signin_modal():
                logger.info("Session expired — sign-in modal appeared after Book click.")
                if self._auto_login_in_modal():
                    # Re-click Book after logging in
                    self.page.wait_for_timeout(2000)
                    clicked = False
                    for sel in book_selectors:
                        try:
                            btn = self.page.locator(sel).first
                            if btn.is_visible(timeout=3000):
                                btn.click()
                                logger.info(f"Re-clicked 'Book' after login via '{sel}'")
                                clicked = True
                                break
                        except Exception:
                            continue
                    if not clicked:
                        logger.error("Book button not found after re-login.")
                        return False
                    self.page.wait_for_timeout(3000)
                else:
                    logger.error("Auto-login failed during booking flow.")
                    return False

            # Extract and cache sitekey (auto-saves to config.yaml on first discovery)
            sitekey = self._extract_recaptcha_sitekey()
            if sitekey and sitekey != self._cached_sitekey:
                self._maybe_start_prewarming_with_sitekey(sitekey)

            # Step 2: Select date
            logger.info("[Step 2/5] Selecting date...")
            if not self._select_date_in_modal():
                try:
                    self.page.screenshot(path="/home/h2s-housing/debug_date_fail.png")
                    logger.info("Saved debug screenshot: debug_date_fail.png")
                    logger.info(f"Current URL: {self.page.url}")
                    # Log visible elements for debugging
                    modals = self.page.locator('[class*="modal"], [class*="dialog"], [role="dialog"]')
                    logger.info(f"Visible modals/dialogs: {modals.count()}")
                except Exception:
                    pass
                return False
            logger.info(f"Date selected ({time.time() - flow_start:.1f}s)")

            # Step 3: CAPTCHA -- try pre-warmed token first, then on-demand
            logger.info(f"[Step 3/5] Solving reCAPTCHA... ({time.time() - flow_start:.1f}s)")
            captcha_solved = False

            # Strategy 1: Use pre-warmed token
            if self.captcha_solver:
                token = self.captcha_solver.get_prewarmed_token()
                if token:
                    captcha_solved = self._inject_captcha_token(token)
                    if captcha_solved:
                        logger.info(f"CAPTCHA solved instantly with pre-warmed token ({time.time() - flow_start:.1f}s)")
                        self.page.wait_for_timeout(500)

            # Strategy 2: Solve on-demand
            if not captcha_solved and self.captcha_solver:
                logger.info("No pre-warmed token available. Solving on-demand...")
                sk = sitekey or self._cached_sitekey
                if sk:
                    captcha_result = {"token": None}
                    thread = threading.Thread(
                        target=self._solve_captcha_in_background,
                        args=(sk, url, captcha_result),
                        daemon=True,
                    )
                    thread.start()
                    wait_time = self.captcha_wait_seconds + 10
                    logger.info(f"Waiting for 2Captcha (up to {wait_time}s)...")
                    thread.join(timeout=wait_time)
                    if captcha_result["token"]:
                        captcha_solved = self._inject_captcha_token(captcha_result["token"])
                        if captcha_solved:
                            logger.info(f"CAPTCHA token injected ({time.time() - flow_start:.1f}s)")
                            self.page.wait_for_timeout(500)
                    else:
                        logger.warning("2Captcha on-demand failed.")

            if not captcha_solved:
                logger.warning("reCAPTCHA may not be solved yet. Please solve it manually in the browser window.")

            # Step 4: Click 'Continue to payment'
            logger.info(f"[Step 4/5] Clicking 'Continue to payment' ({time.time() - flow_start:.1f}s)")
            continue_btn = None
            for sel in ['button:has-text("Continue to payment")',
                        'button:has-text("Doorgaan naar betaling")',
                        'button:has-text("Continue")']:
                try:
                    btn = self.page.locator(sel).first
                    if btn.is_visible(timeout=5000):
                        continue_btn = btn
                        break
                except Exception:
                    continue
            if not continue_btn:
                logger.error("'Continue to payment' button not found.")
                return False

            continue_btn.click()
            logger.info(f"Clicked 'Continue to payment' ({time.time() - flow_start:.1f}s)")

            # Wait for checkout page to load (may be SPA navigation or full redirect)
            try:
                self.page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            self.page.wait_for_timeout(2000)
            logger.info(f"Checkout page URL: {self.page.url}")

            # Step 5: Checkout
            if not self._handle_checkout():
                return False

            elapsed = time.time() - flow_start
            logger.info("=" * 50)
            logger.info(f"ORDER PLACED SUCCESSFULLY (Total: {elapsed:.1f}s)")
            logger.info("Check the browser / payment provider to complete payment.")
            logger.info("=" * 50)
            return True

        except Exception as e:
            logger.error(f"Booking error: {e}")
            return False

    def stop(self):
        """Clean up browser resources and stop pre-warming."""
        if self.captcha_solver:
            self.captcha_solver.stop_prewarming()
        try:
            if self.context:
                self.context.close()
            if self.playwright:
                self.playwright.stop()
            logger.info("Browser closed.")
        except Exception as e:
            logger.error(f"Error closing browser: {e}")



