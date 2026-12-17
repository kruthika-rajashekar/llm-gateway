"""AI providers: Google Gemini, OpenAI, and an offline "demo" provider.

Each provider takes a prompt and returns a ProviderReply, or raises ProviderError.
Only Python's standard library is used to call the APIs (urllib), so there is no
SDK to install or keep up to date.
"""

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

# Errors worth trying again on the same provider once (rate limits, server errors).
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


@dataclass
class ProviderReply:
    text: str
    model: str
    input_tokens: int
    output_tokens: int


class ProviderError(Exception):
    def __init__(self, message: str, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


def _post_json(url: str, payload: dict, headers: dict, timeout: float) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers}, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = json.loads(error.read().decode("utf-8")).get("error", {}).get("message", "")
        except Exception:  # noqa: BLE001
            pass
        raise ProviderError(f"HTTP {error.code} {detail}".strip()[:200], error.code,
                            retryable=error.code in RETRYABLE_STATUS) from None
    except (urllib.error.URLError, TimeoutError) as error:
        raise ProviderError(f"Network error: {getattr(error, 'reason', error)}", retryable=True) from None
    except json.JSONDecodeError:
        raise ProviderError("Provider sent a response that is not JSON") from None


class GeminiProvider:
    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, api_key: str, model: str, timeout: float):
        self.api_key, self.model, self.timeout = api_key, model, timeout

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def generate(self, prompt: str, max_tokens: int) -> ProviderReply:
        data = _post_json(
            self.URL.format(model=self.model),
            {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
             "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.4}},
            {"x-goog-api-key": self.api_key}, self.timeout,
        )
        try:
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts).strip()
        except (KeyError, IndexError, TypeError):
            raise ProviderError("Gemini returned no answer (it may have been blocked)") from None
        usage = data.get("usageMetadata", {})
        return ProviderReply(text, data.get("modelVersion", self.model),
                             int(usage.get("promptTokenCount", 0)), int(usage.get("candidatesTokenCount", 0)))


class OpenAIProvider:
    name = "openai"
    URL = "https://api.openai.com/v1/chat/completions"

    def __init__(self, api_key: str, model: str, timeout: float):
        self.api_key, self.model, self.timeout = api_key, model, timeout

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def generate(self, prompt: str, max_tokens: int) -> ProviderReply:
        data = _post_json(
            self.URL,
            {"model": self.model, "messages": [{"role": "user", "content": prompt}],
             "max_completion_tokens": max_tokens, "temperature": 0.4},
            {"Authorization": f"Bearer {self.api_key}"}, self.timeout,
        )
        try:
            text = (data["choices"][0]["message"]["content"] or "").strip()
        except (KeyError, IndexError, TypeError):
            raise ProviderError("OpenAI returned no answer") from None
        usage = data.get("usage", {})
        return ProviderReply(text, data.get("model", self.model),
                             int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)))


class DemoProvider:
    """Offline provider for testing and demos: no API key, no internet, no cost.

    It replies by showing exactly what it received, which proves the privacy
    shield works: you will see placeholders like [AADHAAR_1], never the real data.
    """
    name = "demo"
    configured = True

    def __init__(self, delay: float = 0.05):
        self.model = "demo-echo"
        self.delay = delay

    def generate(self, prompt: str, max_tokens: int) -> ProviderReply:
        time.sleep(self.delay)
        words = len(prompt.split())
        text = f"[demo provider] This is exactly what I received: \"{prompt}\""
        return ProviderReply(text, self.model, words, len(text.split()))


def build_providers(settings) -> dict:
    return {
        "gemini": GeminiProvider(settings.gemini_api_key, settings.gemini_model, settings.request_timeout),
        "openai": OpenAIProvider(settings.openai_api_key, settings.openai_model, settings.request_timeout),
        "demo": DemoProvider(),
    }
