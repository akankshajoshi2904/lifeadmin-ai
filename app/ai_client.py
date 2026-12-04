import base64
import os
from typing import TypeVar

from dotenv import load_dotenv
from openai import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AuthenticationError,
    OpenAI,
    RateLimitError,
)
from pydantic import BaseModel, ValidationError

load_dotenv()

T = TypeVar("T", bound=BaseModel)
DEFAULT_MODEL = os.getenv("OPENAI_MODEL", "gpt-5-mini")


class OpenAIUnavailableError(RuntimeError):
    """Raised when OpenAI credentials are missing or not configured."""


class OpenAIRequestError(RuntimeError):
    """Raised when an OpenAI API request fails or returns invalid data."""


def get_openai_api_key() -> str | None:
    """Resolve OPENAI_API_KEY from environment variables or Streamlit secrets."""
    key = os.getenv("OPENAI_API_KEY")
    if key and key.strip():
        return key.strip()

    try:
        import streamlit as st

        secret_key = st.secrets.get("OPENAI_API_KEY")
        if isinstance(secret_key, str) and secret_key.strip():
            return secret_key.strip()
    except Exception:
        pass

    return None


def has_openai_api_key() -> bool:
    """Return True when an OpenAI API key is configured."""
    return get_openai_api_key() is not None


def get_openai_client(timeout: float = 20.0) -> OpenAI | None:
    """Create an OpenAI client when credentials are available."""
    key = get_openai_api_key()
    if not key:
        return None
    return OpenAI(
        api_key=key,
        max_retries=1,
        timeout=timeout,
    )


# Backwards-compatible module-level client reference.
client = get_openai_client(timeout=15.0)


def _active_client(timeout: float = 20.0) -> OpenAI:
    """Return an active OpenAI client or raise OpenAIUnavailableError."""
    if client is not None and not isinstance(client, OpenAI):
        # Support unit tests that patch app.ai_client.client directly.
        return client

    key = get_openai_api_key()
    if not key:
        raise OpenAIUnavailableError(
            "OpenAI API key is missing. Add OPENAI_API_KEY to .env or Streamlit Secrets."
        )

    if client is not None and getattr(client, "api_key", None) == key:
        return client

    return OpenAI(api_key=key, max_retries=1, timeout=timeout)


def _translate_openai_error(exc: Exception) -> OpenAIRequestError:
    """Convert OpenAI SDK exceptions into safe, user-friendly errors."""
    if isinstance(exc, APITimeoutError):
        return OpenAIRequestError("The AI service timed out. Please try again.")
    if isinstance(exc, RateLimitError):
        return OpenAIRequestError(
            "OpenAI API quota or rate limit was reached. Please check billing or retry shortly."
        )
    if isinstance(exc, AuthenticationError):
        return OpenAIRequestError(
            "OpenAI authentication failed. Verify your configured API key."
        )
    if isinstance(exc, APIConnectionError):
        return OpenAIRequestError(
            "Could not connect to the OpenAI API. Check network connectivity."
        )
    if isinstance(exc, (ValidationError, ValueError)):
        return OpenAIRequestError(
            "The AI model returned an unexpected response format."
        )
    if isinstance(exc, APIError):
        return OpenAIRequestError(
            "The AI service returned an error. Please retry shortly."
        )
    return OpenAIRequestError(
        "OpenAI request failed. Check API quota, credentials, network connection, and model access."
    )


def ask_ai(
    prompt: str,
    *,
    instructions: str | None = None,
    model: str | None = None,
    timeout: float = 20.0,
) -> str:
    """Request a plain-text response from OpenAI or raise a clear error."""
    active = _active_client(timeout=timeout)

    try:
        kwargs = {
            "model": model or DEFAULT_MODEL,
            "input": prompt,
        }
        if instructions:
            kwargs["instructions"] = instructions

        response = active.responses.create(**kwargs)
        text = getattr(response, "output_text", None)
        if not text:
            raise ValueError("Empty response from OpenAI.")
        return text
    except (OpenAIUnavailableError, OpenAIRequestError):
        raise
    except Exception as exc:
        raise _translate_openai_error(exc) from exc


def ask_ai_structured(
    prompt: str,
    text_format: type[T],
    *,
    instructions: str | None = None,
    model: str | None = None,
    timeout: float = 20.0,
) -> T:
    """Request a structured Pydantic response from OpenAI with validation."""
    active = _active_client(timeout=timeout)

    try:
        kwargs = {
            "model": model or DEFAULT_MODEL,
            "input": prompt,
            "text_format": text_format,
        }
        if instructions:
            kwargs["instructions"] = instructions

        response = active.responses.parse(**kwargs)
        parsed = getattr(response, "output_parsed", None)
        if parsed is not None:
            return parsed

        raw_text = getattr(response, "output_text", None)
        if raw_text:
            return text_format.model_validate_json(raw_text)

        raise ValueError("No structured payload returned.")
    except (OpenAIUnavailableError, OpenAIRequestError):
        raise
    except Exception as exc:
        raise _translate_openai_error(exc) from exc


def ask_ai_vision_ocr(
    image_items: list[tuple[bytes, str]],
    prompt: str,
    *,
    model: str | None = None,
    timeout: float = 30.0,
) -> str:
    """Extract text from page/embedded images using OpenAI multimodal input."""
    if not image_items:
        raise ValueError("No images provided for OCR.")

    active = _active_client(timeout=timeout)

    content: list[dict] = [{"type": "input_text", "text": prompt}]
    for raw_bytes, mime_type in image_items[:6]:
        encoded = base64.b64encode(raw_bytes).decode("ascii")
        content.append(
            {
                "type": "input_image",
                "image_url": f"data:{mime_type};base64,{encoded}",
            }
        )

    try:
        response = active.responses.create(
            model=model or DEFAULT_MODEL,
            input=[{"role": "user", "content": content}],
        )
        return (getattr(response, "output_text", None) or "").strip()
    except (OpenAIUnavailableError, OpenAIRequestError):
        raise
    except Exception as exc:
        raise _translate_openai_error(exc) from exc
