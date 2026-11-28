import html
import json
import os
from pathlib import Path
from typing import Optional

import requests
from dotenv import load_dotenv
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

# Ordered by preference: try primary first, fall back to lighter/available models on errors
MODELS_TO_TRY = [
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemma-4-26b-a4b-it",
]


class OfferAnalysis(BaseModel):
    is_acting_offer: bool = Field(description="True if this post is a casting call or acting gig")
    is_relevant: bool = Field(description="True if it matches the candidate's criteria.json")
    relevance_score: int = Field(description="1 to 10 score against criteria")
    offer_type: str = Field(description="e.g. Commercial, Student Film, TV, Theater, Unclear")
    compensation: str = Field(description="Paid, Unpaid / Credit only, or Unclear")
    dates_and_location: str = Field(description="Shoot/rehearsal dates and city in Israel")
    english_summary: str = Field(description="Concise 2-4 bullet English summary of role & details")
    how_to_apply: str = Field(description="Phone, email, link, or instructions from text/image")
    draft_reply: Optional[str] = Field(
        default=None,
        description="Short polite application message in Hebrew or English if relevant",
    )


def _build_config(model_name: str) -> types.GenerateContentConfig:
    # Gemma IT models often don't support response_schema/json_schema the same way Gemini models do
    if model_name.startswith("gemma-"):
        return types.GenerateContentConfig(temperature=0.2)

    config_kwargs = {
        "response_mime_type": "application/json",
        "response_schema": OfferAnalysis,
    }
    if model_name.startswith("gemini-3"):
        config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level="LOW")
    else:
        config_kwargs["temperature"] = 0.2

    return types.GenerateContentConfig(**config_kwargs)


def analyze_post(
    hebrew_text: str,
    criteria: dict,
    image_path: Optional[str] = None,
    models: Optional[list[str]] = None,
) -> OfferAnalysis:
    api_key = os.getenv("AI_API_KEY") or os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("Missing AI_API_KEY or GEMINI_API_KEY in environment / .env")

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=30_000),
    )

    prompt = f"""
You are an assistant helping an actor evaluate Hebrew casting calls from Facebook groups.
Read BOTH the Hebrew post text and any attached casting flyer image (if provided).
Evaluate the offer strictly against these candidate criteria:
{json.dumps(criteria, ensure_ascii=False, indent=2)}

Hebrew Post Text:
\"\"\"
{hebrew_text}
\"\"\"
"""
    contents: list = [prompt]

    if image_path and Path(image_path).exists():
        img_bytes = Path(image_path).read_bytes()
        mime = "image/png" if image_path.lower().endswith(".png") else "image/jpeg"
        contents.append(types.Part.from_bytes(data=img_bytes, mime_type=mime))

    model_candidates = models or MODELS_TO_TRY
    errors_seen: list[str] = []

    for model_name in model_candidates:
        try:
            print(f"Trying model: {model_name}...", flush=True)
            response = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=_build_config(model_name),
            )
            if not response.text:
                raise ValueError("Empty response text from model")

            parsed = OfferAnalysis.model_validate_json(response.text)
            print(f"Succeeded with model: {model_name}", flush=True)
            return parsed

        except errors.APIError as exc:
            msg = f"{model_name} -> APIError {exc.code}: {exc.message}"
            print(f"Warning: {msg}", flush=True)
            errors_seen.append(msg)
        except Exception as exc:
            msg = f"{model_name} -> {type(exc).__name__}: {exc}"
            print(f"Warning: {msg}", flush=True)
            errors_seen.append(msg)

    raise RuntimeError("All models failed:\n" + "\n".join(errors_seen))

def send_telegram_alert(analysis: OfferAnalysis, group_name: str, post_url: str) -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]

    # Escape dynamic fields for Telegram HTML parse_mode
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

    resp = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={
            "chat_id": chat_id,
            "text": "\n".join(lines),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=15,
    )
    resp.raise_for_status()


if __name__ == "__main__":
    criteria = json.loads(Path("../config/criteria.json").read_text(encoding="utf-8"))

    # Mock Hebrew casting post (change details to test both matching and non-matching cases)
    mock_hebrew_post = """
    דרושה שחקנית בגילאי 24-32 לפרסומת דיגיטל למותג קפה מוכר!
    יום צילום אחד בתל אביב בתאריך 15.12.
    תשלום מלא + נסיעות.
    נא לשלוח שואוריל, תמונות עדכניות וגיל למייל: casting.demo@example.com
    או בוואטסאפ: 050-0000000
    """

    # Optional: put a real screenshot of a Hebrew casting flyer at data/sample_flyer.jpg to test OCR
    # sample_image = "data/sample_flyer.jpg"

    print("1. Analyzing mock post with Gemini...")
    result = analyze_post(mock_hebrew_post, criteria, image_path=None)
    print(result.model_dump_json(indent=2))

    if result.is_acting_offer and result.is_relevant:
        print("2. Relevant offer found! Sending to Telegram...")
        send_telegram_alert(
            result,
            group_name="אודישנים ומשחק בישראל (Mock)",
            post_url="https://www.facebook.com/groups/6192983283/",
        )
        print("Sent! Check your Telegram.")
    else:
        print("2. Filtered out (not relevant to criteria.json).")


# import os
# from pathlib import Path
# from dotenv import load_dotenv
# from google import genai
# from google.genai import types

# load_dotenv(Path(__file__).resolve().parent.parent / ".env")  # adjust if .env is in project root

# api_key = os.getenv("AI_API_KEY") or os.getenv("GEMINI_API_KEY")
# print("Key found:", bool(api_key), flush=True)

# client = genai.Client(
#     api_key=api_key,
#     http_options=types.HttpOptions(timeout=20_000),  # 20s timeout in milliseconds
# )

# print("Listing available models...", flush=True)
# models = [m.name for m in client.models.list()]
# print("Sample models:", models[:8], flush=True)

# print("Sending quick ping...", flush=True)
# resp = client.models.generate_content(
#     model="gemini-3.8-flash",
#     contents="Reply with OK",
#     config=types.GenerateContentConfig(
#         thinking_config=types.ThinkingConfig(thinking_level="LOW"),
#     ),
# )
# print("Response:", resp.text, flush=True)