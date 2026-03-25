import os
import yaml
import warnings
import requests
import threading
import logging
from datetime import datetime

warnings.filterwarnings("ignore", message="Unverified HTTPS request")

# Initialize logger
logger = logging.getLogger("Notifier")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()]
)


class Notifier:
    def __init__(self):
        config = self._load_config()

        # Telegram configuration
        telegram_cfg = config.get("telegram", {})
        self.telegram_token = telegram_cfg.get("token")
        self.telegram_chat_id = telegram_cfg.get("chat_id")

    def _load_config(self):
        root_path = os.path.dirname(os.path.abspath(__file__))
        config_path = os.path.join(root_path, "config.yaml")

        with open(config_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)

    def send_all(self,
                 title="New Listing Found",
                 long_content="",
                 short_content="",
                 url=None,
                 send_telegram=False,
                 **kwargs):
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        message = f"{long_content}\n🕒 Sent at: {timestamp}"

        if send_telegram and self.telegram_token and self.telegram_chat_id:
            t = threading.Thread(target=self._send_telegram, args=(message,))
            t.start()
            t.join()

        logger.info("Notification sent successfully")

    def _send_telegram(self, message: str):
        try:
            url = f'https://api.telegram.org/bot{self.telegram_token}/sendMessage'
            data = {'chat_id': self.telegram_chat_id, 'text': message}
            response = requests.post(url, data=data, verify=False)
            logger.info('[Telegram] Status: %s', response.status_code)
        except Exception as e:
            logger.error('[Telegram] Error: %s', e)


if __name__ == "__main__":
    notifier = Notifier()
    notifier.send_all(
        title="Test Notification",
        long_content="This is a test notification",
        send_telegram=True,
    )
