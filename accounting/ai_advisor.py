import logging
import os
from google import genai
from google.genai import types

logger = logging.getLogger(__name__)


def summarize_ledger_health(duplicates: list[dict], net_diff: str,user=None) -> str:
    if user is not None:
            from .services import check_subscription_and_quota
    
            allowed, reason = check_subscription_and_quota(
                user=user,
                units=1,
                log_blocked=True,
                action_context="ai_advisor",
            )
            if not allowed:
                return f"AI advisor blocked: {reason}"
    
    if os.getenv("AI_ENABLED", "True").lower() not in ("true", "1", "yes"):
        return "AI summary disabled by administrator."

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        return "AI summary skipped: GEMINI_API_KEY not set."

    safe_duplicates = list(duplicates)[:10] if duplicates else []
    safe_net_diff = str(net_diff)[:60]

    prompt = (
        "You are a concise accounting assistant. Do NOT calculate or invent numbers.\n"
        f"Duplicate entry groups found (up to 10 shown): {safe_duplicates}\n"
        f"Net account balance sum: {safe_net_diff}\n"
        "Give 3 short bullet points in Arabic advising the accountant on what to review."
    )
    if user is not None:
        from .services import check_subscription_and_quota

        allowed, reason = check_subscription_and_quota(
            user=user,
            units=1,
            log_blocked=True,
            action_context="ai_advisor",
        )
        if not allowed:
            return f"AI advisor blocked: {reason}"

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                max_output_tokens=220,
                temperature=0.2,
            ),
        )
        return response.text or "No summary returned."
    except Exception as exc:
        logger.warning("Gemini summary fallback triggered: %s", exc)
        return "AI summary temporarily unavailable; review duplicate groups and ledger totals manually."