import json
import os
from pathlib import Path
from typing import Optional

from google import genai
from google.genai import errors, types
from pydantic import BaseModel, Field, ValidationError

MODELS_TO_TRY = [
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
]


class OfferAnalysis(BaseModel):
    is_acting_offer: bool = Field(description="True if this post is a casting call or acting gig")
    decision_reason: str = Field(
        description="1-2 sentence explanation in English of why this post matched or was rejected against criteria.json"
    )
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


def _build_thinking_config(thinking_level: str = "LOW") -> Optional[types.ThinkingConfig]:
    """Build ThinkingConfig across both newer (thinking_level) and older (thinking_budget) google-genai SDKs."""
    thinking_cls = getattr(types, "ThinkingConfig", None)
    if thinking_cls is None:
        return None

    model_fields = getattr(thinking_cls, "model_fields", {})

    # 1. Newer google-genai SDKs: use thinking_level (prefer ThinkingLevel enum if available)
    if "thinking_level" in model_fields:
        level_enum = getattr(types, "ThinkingLevel", None)
        level_value = getattr(level_enum, thinking_level.upper(), thinking_level.upper()) if level_enum else thinking_level.upper()
        try:
            return thinking_cls(thinking_level=level_value)
        except (ValidationError, TypeError, ValueError):
            pass

    # 2. Older google-genai SDKs: fall back to low token thinking_budget
    if "thinking_budget" in model_fields:
        try:
            return thinking_cls(thinking_budget=512)
        except (ValidationError, TypeError, ValueError):
            pass

    # 3. Last resort: default ThinkingConfig or None (uses model's default thinking)
    try:
        return thinking_cls()
    except Exception:
        return None


def _build_config(model_name: str, use_thinking_config: bool = True) -> types.GenerateContentConfig:
    config_kwargs: dict = {
        "response_mime_type": "application/json",
        "response_schema": OfferAnalysis,
    }
    if model_name.startswith(("gemini-3", "gemini-4")):
        if use_thinking_config:
            thinking_cfg = _build_thinking_config("LOW")
            if thinking_cfg is not None:
                config_kwargs["thinking_config"] = thinking_cfg
    else:
        config_kwargs["temperature"] = 0.2

    return types.GenerateContentConfig(**config_kwargs)


def _guess_mime_type(image_path: str) -> str:
    lower = image_path.lower()
    if lower.endswith(".png"):
        return "image/png"
    if lower.endswith(".webp"):
        return "image/webp"
    return "image/jpeg"


def analyze_post(
    hebrew_text: str,
    criteria: dict,
    image_paths: Optional[list[str]] = None,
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
Read BOTH the Hebrew post text and any attached casting flyer image(s) (if provided).
Evaluate the offer strictly against these candidate criteria:
{json.dumps(criteria, ensure_ascii=False, indent=2)}

Hebrew Post Text:
\"\"\"
{hebrew_text}
\"\"\"
"""
    contents: list = [prompt]

    for img_path in image_paths or []:
        path_obj = Path(img_path)
        if path_obj.exists():
            img_bytes = path_obj.read_bytes()
            mime = _guess_mime_type(img_path)
            contents.append(types.Part.from_bytes(data=img_bytes, mime_type=mime))

    model_candidates = models or MODELS_TO_TRY
    errors_seen: list[str] = []

    for model_name in model_candidates:
        # Try with explicit thinking config first; if rejected by SDK/API, retry once without it
        for use_thinking in (True, False):
            try:
                if use_thinking:
                    print(f"Trying model: {model_name}...", flush=True)
                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=_build_config(model_name, use_thinking_config=use_thinking),
                )
                if not response.text:
                    raise ValueError("Empty response text from model")

                parsed = OfferAnalysis.model_validate_json(response.text)
                print(f"Succeeded with model: {model_name}", flush=True)
                return parsed

            except (ValidationError, TypeError) as exc:
                if use_thinking:
                    print(
                        f"Note: {model_name} rejected ThinkingConfig ({type(exc).__name__}); retrying with default thinking...",
                        flush=True,
                    )
                    continue
                msg = f"{model_name} -> {type(exc).__name__}: {exc}"
                print(f"Warning: {msg}", flush=True)
                errors_seen.append(msg)
                break

            except errors.APIError as exc:
                # If the API rejects thinking_level / thinking_budget for a specific model, retry without thinking_config
                if use_thinking and exc.code == 400 and "thinking" in str(exc.message).lower():
                    print(
                        f"Note: {model_name} API rejected thinking_config; retrying without it...",
                        flush=True,
                    )
                    continue
                msg = f"{model_name} -> APIError {exc.code}: {exc.message}"
                print(f"Warning: {msg}", flush=True)
                errors_seen.append(msg)
                break

            except Exception as exc:
                msg = f"{model_name} -> {type(exc).__name__}: {exc}"
                print(f"Warning: {msg}", flush=True)
                errors_seen.append(msg)
                break

    raise RuntimeError("All models failed:\n" + "\n".join(errors_seen))