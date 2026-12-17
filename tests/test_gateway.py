"""Tests for the LLM Gateway. Run from the project folder:  python -m pytest -q

Uses a temporary SQLite database by default. To also test against PostgreSQL:
    set TEST_DATABASE_URL=postgresql://user:password@localhost:5432/llm_gateway_test
"""

import io
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from llmgateway.config import Settings  # noqa: E402
from llmgateway.gateway import Gateway  # noqa: E402
from llmgateway.pricing import estimate_cost_usd  # noqa: E402
from llmgateway.privacy import mask, unmask, verhoeff_check_digit, verhoeff_valid  # noqa: E402
from llmgateway.providers import (DemoProvider, GeminiProvider, OpenAIProvider,  # noqa: E402
                                  ProviderError, ProviderReply)
from llmgateway.router import CircuitBreaker, Router  # noqa: E402
from llmgateway.server import create_server  # noqa: E402
from llmgateway.storage import Storage, hash_key  # noqa: E402

VALID_AADHAAR = "23456789012" + verhoeff_check_digit("23456789012")   # 234567890124


# ---------------------------------------------------------------- helpers
class FakeProvider:
    """A provider we fully control: it can fail N times, then answer."""

    def __init__(self, name, fail_times=0, error=None, configured=True):
        self.name, self.model, self.configured = name, f"{name}-model", configured
        self.fail_times, self.error, self.calls, self.prompts = fail_times, error, 0, []

    def generate(self, prompt, max_tokens):
        self.calls += 1
        self.prompts.append(prompt)
        if self.calls <= self.fail_times:
            raise self.error or ProviderError("boom", 500, retryable=False)
        return ProviderReply(f"{self.name} says: {prompt}", self.model, 100, 50)


def make_settings(tmp_path, **overrides) -> Settings:
    settings = Settings(sqlite_path=str(tmp_path / "test.db"), provider_order=["gemini", "openai"])
    db_url = os.environ.get("TEST_DATABASE_URL")
    if db_url and overrides.pop("postgres", False):
        settings.database_url = db_url
    for key, value in overrides.items():
        setattr(settings, key, value)
    return settings


def make_gateway(tmp_path, gemini=None, openai=None, **overrides):
    settings = make_settings(tmp_path, **overrides)
    providers = {"gemini": gemini or FakeProvider("gemini"), "openai": openai or FakeProvider("openai"),
                 "demo": DemoProvider(delay=0)}
    return Gateway(settings, providers=providers)


# ---------------------------------------------------------------- privacy shield
def test_verhoeff_matches_known_values():
    assert verhoeff_check_digit("236") == "3" and verhoeff_valid("2363")
    assert not verhoeff_valid("2364")
    assert verhoeff_valid(VALID_AADHAAR)


def test_mask_hides_indian_personal_data_and_restores_it():
    text = (f"Aadhaar {VALID_AADHAAR[:4]} {VALID_AADHAAR[4:8]} {VALID_AADHAAR[8:]}, PAN ABCPE1234F, "
            "phone +91 98765 43210, mail asha.k@example.com")
    result = mask(text)
    assert "ABCPE1234F" not in result.text and "98765" not in result.text and "@" not in result.text
    assert VALID_AADHAAR[:4] not in result.text
    assert result.counts == {"aadhaar": 1, "pan": 1, "email": 1, "phone": 1}
    assert unmask(result.text, result.mapping) == text


@pytest.mark.parametrize("text", [
    "Order ID 234567890123 is delayed",        # 12 digits but fails the Aadhaar checksum
    "Invoice ABCDE1234F",                      # 4th letter D is not a valid PAN holder type
    "Call 12345 67890",                        # mobile numbers start with 6-9
    "The year 2026 had 365 days",
])
def test_mask_leaves_normal_text_alone(text):
    assert mask(text).text == text


def test_same_value_gets_same_placeholder():
    result = mask("PAN ABCPE1234F and again ABCPE1234F")
    assert result.text == "PAN [PAN_1] and again [PAN_1]"


# ---------------------------------------------------------------- router and circuit breaker
def test_router_falls_back_when_first_provider_fails():
    gemini, openai = FakeProvider("gemini", fail_times=1), FakeProvider("openai")
    router = Router({"gemini": gemini, "openai": openai}, ["gemini", "openai"], CircuitBreaker(3, 60))
    result = router.route("hi", 50)
    assert result.provider == "openai" and result.fallback_used
    assert [a.status for a in result.attempts] == ["failed", "ok"]


def test_router_retries_retryable_errors_once():
    gemini = FakeProvider("gemini", fail_times=1, error=ProviderError("rate limited", 429, retryable=True))
    router = Router({"gemini": gemini}, ["gemini"], CircuitBreaker(3, 60))
    with mock.patch("llmgateway.router.time.sleep"):
        result = router.route("hi", 50)
    assert result.provider == "gemini" and gemini.calls == 2


def test_router_skips_providers_without_keys():
    router = Router({"gemini": FakeProvider("gemini", configured=False), "openai": FakeProvider("openai")},
                    ["gemini", "openai"], CircuitBreaker(3, 60))
    result = router.route("hi", 50)
    assert result.provider == "openai" and result.attempts[0].detail == "no API key set"


def test_circuit_breaker_opens_and_recovers():
    now = [0.0]
    breaker = CircuitBreaker(threshold=2, cooldown_seconds=30, clock=lambda: now[0])
    breaker.record_failure("gemini")
    assert breaker.allow("gemini")
    breaker.record_failure("gemini")
    assert not breaker.allow("gemini") and breaker.state("gemini").startswith("open")
    now[0] = 31
    assert breaker.allow("gemini")            # half-open: one test request allowed
    breaker.record_success("gemini")
    assert breaker.state("gemini") == "closed"


# ---------------------------------------------------------------- real provider formats (mocked HTTP)
def _fake_urlopen(payload: dict):
    response = mock.MagicMock()
    response.__enter__.return_value.read.return_value = json.dumps(payload).encode()
    return response


def test_gemini_provider_parses_reply_and_tokens():
    payload = {"candidates": [{"content": {"parts": [{"text": "Namaste!"}]}}],
               "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 3}, "modelVersion": "gemini-x"}
    with mock.patch("urllib.request.urlopen", return_value=_fake_urlopen(payload)) as call:
        reply = GeminiProvider("key-123", "gemini-x", 5).generate("Say hi", 50)
    assert (reply.text, reply.input_tokens, reply.output_tokens) == ("Namaste!", 12, 3)
    assert call.call_args.args[0].headers["X-goog-api-key"] == "key-123"


def test_openai_provider_parses_reply_and_tokens():
    payload = {"choices": [{"message": {"content": "Hello!"}}], "model": "gpt-x",
               "usage": {"prompt_tokens": 9, "completion_tokens": 2}}
    with mock.patch("urllib.request.urlopen", return_value=_fake_urlopen(payload)) as call:
        reply = OpenAIProvider("sk-test", "gpt-x", 5).generate("Say hi", 50)
    assert (reply.text, reply.input_tokens, reply.output_tokens) == ("Hello!", 9, 2)
    assert call.call_args.args[0].headers["Authorization"] == "Bearer sk-test"


def test_provider_http_errors_become_provider_errors():
    error = urllib.error.HTTPError("u", 429, "Too Many Requests", {},
                                   io.BytesIO(b'{"error": {"message": "quota exceeded"}}'))
    with mock.patch("urllib.request.urlopen", side_effect=error):
        with pytest.raises(ProviderError) as info:
            GeminiProvider("k", "m", 5).generate("hi", 10)
    assert info.value.status == 429 and info.value.retryable and "quota exceeded" in str(info.value)


def test_cost_estimate():
    assert estimate_cost_usd("gemini", 1_000_000, 1_000_000, {"gemini": (0.30, 2.50)}) == 2.80


# ---------------------------------------------------------------- full gateway flow
@pytest.mark.parametrize("postgres", [False, pytest.param(True, marks=pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="set TEST_DATABASE_URL to test PostgreSQL"))])
def test_full_chat_flow(tmp_path, postgres):
    gemini = FakeProvider("gemini")
    gw = make_gateway(tmp_path, gemini=gemini, postgres=postgres)
    key = gw.storage.create_user(f"user-{tmp_path.name}"[:40], daily_request_limit=5)

    status, body = gw.chat(key, {"prompt": f"My PAN is ABCPE1234F and Aadhaar {VALID_AADHAAR}"})
    assert status == 200 and body["provider"] == "gemini"
    assert "ABCPE1234F" not in gemini.prompts[0] and VALID_AADHAAR not in gemini.prompts[0]   # provider never saw it
    assert "ABCPE1234F" in body["reply"]                                                      # user gets it back
    assert body["privacy"]["masked"] == {"aadhaar": 1, "pan": 1}
    assert body["usage"]["estimated_cost_usd"] == estimate_cost_usd("gemini", 100, 50, gw.settings.prices)
    assert body["limits"]["requests_left_today"] == 4


def test_fallback_through_gateway_and_ledger(tmp_path):
    gw = make_gateway(tmp_path, gemini=FakeProvider("gemini", fail_times=99))
    key = gw.storage.create_user("asha")
    status, body = gw.chat(key, {"prompt": "hello"})
    assert status == 200 and body["provider"] == "openai" and body["fallback_used"]
    stats = gw.storage.stats_today()
    assert stats["fallbacks"] == 1 and stats["ok"] == 1


def test_simulated_outage_works_without_api_key(tmp_path):
    gw = make_gateway(tmp_path, gemini=FakeProvider("gemini", configured=False))
    key = gw.storage.create_user("asha")
    status, body = gw.chat(key, {"prompt": "hi", "simulate_failure": ["gemini"]})
    assert status == 200 and body["provider"] == "openai"
    assert body["attempts"][0]["detail"] == "Simulated outage (demo mode)"


def test_simulated_failures_can_be_turned_off(tmp_path):
    gw = make_gateway(tmp_path, allow_simulated_failures=False)
    key = gw.storage.create_user("asha")
    assert gw.chat(key, {"prompt": "hi", "simulate_failure": ["gemini"]})[0] == 400


def test_all_providers_failing_returns_502(tmp_path):
    gw = make_gateway(tmp_path, gemini=FakeProvider("gemini", fail_times=99),
                      openai=FakeProvider("openai", fail_times=99))
    key = gw.storage.create_user("asha")
    status, body = gw.chat(key, {"prompt": "hi"})
    assert status == 502 and len(body["attempts"]) == 2


def test_daily_request_limit(tmp_path):
    gw = make_gateway(tmp_path)
    key = gw.storage.create_user("trial", daily_request_limit=2)
    assert [gw.chat(key, {"prompt": "hi"})[0] for _ in range(3)] == [200, 200, 429]
    assert gw.storage.stats_today()["rejected"] == 1


def test_daily_cost_limit(tmp_path):
    gw = make_gateway(tmp_path)
    gw.settings.prices["gemini"] = (1000.0, 1000.0)          # make one request expensive
    key = gw.storage.create_user("spender", daily_cost_limit_usd=0.10)
    assert gw.chat(key, {"prompt": "hi"})[0] == 200
    status, body = gw.chat(key, {"prompt": "hi again"})
    assert status == 429 and "cost" in body["error"]


def test_parallel_requests_cannot_beat_the_daily_limit(tmp_path):
    slow = FakeProvider("gemini")
    original = slow.generate
    slow.generate = lambda p, m: (__import__("time").sleep(0.05), original(p, m))[1]
    gw = make_gateway(tmp_path, gemini=slow)
    key = gw.storage.create_user("rush", daily_request_limit=5)
    results = []
    threads = [threading.Thread(target=lambda: results.append(gw.chat(key, {"prompt": "hi"})[0])) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(200) == 5 and results.count(429) == 15


@pytest.mark.parametrize("body", [{}, {"prompt": ""}, {"prompt": "x" * 9000}, {"prompt": "hi", "max_tokens": 0},
                                  {"prompt": "hi", "provider": "unknown"}])
def test_invalid_requests_return_400(tmp_path, body):
    gw = make_gateway(tmp_path)
    key = gw.storage.create_user("asha")
    assert gw.chat(key, body)[0] == 400


def test_bad_or_disabled_key_returns_401(tmp_path):
    gw = make_gateway(tmp_path)
    key = gw.storage.create_user("asha")
    assert gw.chat("wrong-key", {"prompt": "hi"})[0] == 401
    gw.storage.set_active("asha", False)
    assert gw.chat(key, {"prompt": "hi"})[0] == 401


def test_keys_are_stored_only_as_hashes(tmp_path):
    gw = make_gateway(tmp_path)
    key = gw.storage.create_user("asha")
    raw = Path(gw.settings.sqlite_path).read_bytes()
    assert key.encode() not in raw and hash_key(key).encode() in raw


def test_prompts_are_never_stored(tmp_path):
    gw = make_gateway(tmp_path)
    key = gw.storage.create_user("asha")
    gw.chat(key, {"prompt": "TOP-SECRET-PROMPT-TEXT"})
    assert b"TOP-SECRET-PROMPT-TEXT" not in Path(gw.settings.sqlite_path).read_bytes()


# ---------------------------------------------------------------- real HTTP server
def test_http_server_end_to_end(tmp_path):
    gw = make_gateway(tmp_path)
    key = gw.storage.create_user("asha")
    server = create_server(gw, "127.0.0.1", 0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    def request(method, path, body=None, api_key=None):
        req = urllib.request.Request(base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", **({"X-API-Key": api_key} if api_key else {})})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    try:
        status, text = request("POST", "/v1/chat", {"prompt": "Call me on 9876543210"}, key)
        assert status == 200 and json.loads(text)["privacy"]["masked"] == {"phone": 1}
        assert request("POST", "/v1/chat", {"prompt": "hi"})[0] == 401
        assert request("GET", "/health")[0] == 200
        assert json.loads(request("GET", "/v1/usage", api_key=key)[1])["requests_used_today"] == 1
        status, text = request("POST", "/v1/mask", {"text": "PAN ABCPE1234F"}, key)
        assert json.loads(text)["masked_text"] == "PAN [PAN_1]"
        status, html = request("GET", "/")
        assert status == 200 and "LLM Gateway" in html and "asha" in html
        assert request("GET", "/nope")[0] == 404
    finally:
        server.shutdown()
