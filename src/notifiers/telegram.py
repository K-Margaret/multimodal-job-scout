import html
import os
import requests

from src.notifiers.base import Notifier
from src.processors.analyzer import OfferAnalysis


class TelegramNotifier(Notifier):
    name = "telegram"

    def __init__(self) -> None:
        self.token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
        self.chat_id = os.environ["TELEGRAM_CHAT_ID"].strip()
        if "=" in self.token or ":" not in self.token:
            raise ValueError("Invalid TELEGRAM_BOT_TOKEN format in .env")

    def _post_html(self, text: str) -> None:
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        resp = requests.post(
            url,
            json={
                "chat_id": self.chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        resp.raise_for_status()

    def send_offer(self, analysis: OfferAnalysis, group_name: str, post_url: str) -> None:
        e = html.escape
        lines = [
            f"🎭 <b>Acting Offer (Score: {analysis.relevance_score}/10)</b>",
            f"<b>Group:</b> {e(group_name)}",
            f"<b>Type:</b> {e(analysis.offer_type)} | <b>Pay:</b> {e(analysis.compensation)}",
            f"<b>When & Where:</b> {e(analysis.dates_and_location)}",
            "",
            "<b>Summary:</b>",
            e(analysis.english_summary),
            "",
            f"<b>How to Apply:</b> {e(analysis.how_to_apply)}",
        ]

        if analysis.draft_reply:
            lines.extend(["", "<b>Draft Reply:</b>", f"<code>{e(analysis.draft_reply)}</code>"])

        lines.extend(["", f'<a href="{e(post_url)}">Open Original Post</a>'])
        self._post_html("\n".join(lines))

    def send_status(self, message: str) -> None:
        self._post_html(f"ℹ️ <b>Bot Status:</b> {html.escape(message)}")