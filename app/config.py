import os
from dataclasses import dataclass
from functools import lru_cache

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    whatsapp_token: str = os.getenv("WHATSAPP_TOKEN", "")
    whatsapp_phone_number_id: str = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
    whatsapp_verify_token: str = os.getenv("WHATSAPP_VERIFY_TOKEN", "")
    whatsapp_app_secret: str = os.getenv("WHATSAPP_APP_SECRET", "")
    graph_api_version: str = os.getenv("GRAPH_API_VERSION", "v23.0")

    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    # Tried after GEMINI_MODEL keeps failing with overload/5xx errors. Set to empty to disable.
    gemini_fallback_model: str = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-2.5-flash")

    supabase_url: str = os.getenv("SUPABASE_URL", "")
    supabase_service_key: str = os.getenv("SUPABASE_SERVICE_KEY", "")
    supabase_bucket: str = os.getenv("SUPABASE_BUCKET", "bills")

    business_gstin: str = os.getenv("BUSINESS_GSTIN", "")
    business_name: str = os.getenv("BUSINESS_NAME", "")
    gstr2b_path: str = os.getenv("GSTR2B_PATH", "")
    sales_path: str = os.getenv("SALES_PATH", "")
    api_token: str = os.getenv("API_TOKEN", "")

    lyzr_api_key: str = os.getenv("LYZR_API_KEY", "")
    lyzr_agent_id: str = os.getenv("LYZR_AGENT_ID", "")

    sarvam_api_key: str = os.getenv("SARVAM_API_KEY", "")
    sarvam_model: str = os.getenv("SARVAM_MODEL", "bulbul:v3")
    sarvam_speaker: str = os.getenv("SARVAM_SPEAKER", "")
    voice_language: str = os.getenv("VOICE_LANGUAGE", "hi-IN")
    voice_replies: bool = os.getenv("VOICE_REPLIES", "") == "1"
    demo_seed: bool = os.getenv("DEMO_SEED", "") == "1"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
