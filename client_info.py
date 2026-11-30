import os
from google import genai


def get_client() -> genai.Client:
    """Return a configured Google GenAI client using GEMINI_API_KEY or Vertex AI ADC."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if api_key:
        return genai.Client(api_key=api_key)

    project = (
        os.environ.get("GOOGLE_CLOUD_PROJECT")
        or os.environ.get("GCLOUD_PROJECT")
        or os.environ.get("GOOGLE_CLOUD_QUOTA_PROJECT")
    )
    if not project:
        raise RuntimeError("Set GEMINI_API_KEY or GOOGLE_CLOUD_PROJECT.")

    location = os.environ.get("GOOGLE_CLOUD_LOCATION", "global")
    return genai.Client(vertexai=True, project=project, location=location)


def get_model_name() -> str:
    """Return the single model name used across modifier, planner, executor, and verifier."""
    return os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")