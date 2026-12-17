"""The main request flow, independent of the web server (easy to test).

POST /v1/chat goes through these steps:
  1. Check the API key                      -> 401 if missing or wrong
  2. Check the request body                 -> 400 if invalid
  3. Check today's limits for this user     -> 429 if over the limit
  4. Mask personal data in the prompt       (privacy shield)
  5. Send the masked prompt to a provider   (with fallback and circuit breaker)
  6. Put the personal data back in the reply
  7. Record the request in the usage ledger (never the prompt or reply)
"""

import threading
import time
import uuid

from .config import Settings
from .pricing import estimate_cost_usd
from .privacy import mask, unmask
from .providers import build_providers
from .router import CircuitBreaker, Router
from .storage import Storage

MAX_PROMPT_CHARS = 8000
MAX_OUTPUT_TOKENS = 2048


class Gateway:
    def __init__(self, settings: Settings, storage: Storage | None = None, providers: dict | None = None,
                 breaker: CircuitBreaker | None = None):
        self.settings = settings
        self.storage = storage or Storage(settings)
        self.providers = providers or build_providers(settings)
        self.breaker = breaker or CircuitBreaker(settings.circuit_failure_threshold,
                                                 settings.circuit_cooldown_seconds)
        self.router = Router(self.providers, settings.provider_order, self.breaker)
        # One lock per user, so parallel requests can't slip past the daily limit together.
        self._user_locks: dict[int, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def _user_lock(self, user_id: int) -> threading.Lock:
        with self._locks_guard:
            return self._user_locks.setdefault(user_id, threading.Lock())

    # ---------- helpers ----------
    def authenticate(self, api_key: str | None) -> dict | None:
        return self.storage.find_user(api_key) if api_key else None

    def _limits(self, user: dict) -> dict:
        used = self.storage.usage_today(user["id"])
        return {
            "requests_used_today": used["requests"],
            "requests_left_today": max(0, user["daily_request_limit"] - used["requests"]),
            "cost_used_today_usd": round(used["cost_usd"], 6),
            "cost_limit_usd": user["daily_cost_limit_usd"],
            "resets_at": self.storage.next_reset(),
        }

    # ---------- endpoints ----------
    def health(self) -> tuple[int, dict]:
        providers = {}
        for name in self.settings.provider_order:
            provider = self.providers.get(name)
            providers[name] = {
                "configured": bool(provider and provider.configured),
                "model": getattr(provider, "model", None),
                "circuit": self.breaker.state(name),
            }
        return 200, {"status": "ok", "database": "postgresql" if self.storage.is_postgres else "sqlite",
                     "provider_order": self.settings.provider_order, "providers": providers}

    def usage(self, api_key: str | None) -> tuple[int, dict]:
        user = self.authenticate(api_key)
        if not user:
            return 401, {"error": "Missing or invalid API key. Send it in the X-API-Key header."}
        return 200, {"user": user["name"], **self._limits(user)}

    def mask_preview(self, api_key: str | None, body: dict) -> tuple[int, dict]:
        if not self.authenticate(api_key):
            return 401, {"error": "Missing or invalid API key. Send it in the X-API-Key header."}
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            return 400, {"error": "Send JSON like {\"text\": \"...\"}"}
        result = mask(text[:MAX_PROMPT_CHARS])
        return 200, {"masked_text": result.text, "masked": result.counts, "masked_count": result.total}

    def chat(self, api_key: str | None, body: dict) -> tuple[int, dict]:
        started = time.perf_counter()
        request_id = "req_" + uuid.uuid4().hex[:12]

        # 1. Who is calling?
        user = self.authenticate(api_key)
        if not user:
            return 401, {"error": "Missing or invalid API key. Send it in the X-API-Key header.",
                         "request_id": request_id}

        # 2. Is the request valid?
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return 400, {"error": "Send JSON like {\"prompt\": \"your question\"}", "request_id": request_id}
        if len(prompt) > MAX_PROMPT_CHARS:
            return 400, {"error": f"Prompt is too long (max {MAX_PROMPT_CHARS} characters).", "request_id": request_id}
        max_tokens = body.get("max_tokens", 512)
        if not isinstance(max_tokens, int) or not 1 <= max_tokens <= MAX_OUTPUT_TOKENS:
            return 400, {"error": f"max_tokens must be a whole number from 1 to {MAX_OUTPUT_TOKENS}.",
                         "request_id": request_id}
        preferred = body.get("provider")
        if preferred is not None and preferred not in self.providers:
            return 400, {"error": f"Unknown provider. Use one of: {', '.join(self.providers)}.",
                         "request_id": request_id}
        simulate = body.get("simulate_failure") or []
        if simulate and not self.settings.allow_simulated_failures:
            return 400, {"error": "simulate_failure is turned off on this server.", "request_id": request_id}
        if not isinstance(simulate, list):
            return 400, {"error": "simulate_failure must be a list, like [\"gemini\"].", "request_id": request_id}

        # 3. Is the user within today's limits? Check and reserve a slot in one step.
        empty = dict(provider=None, model=None, latency_ms=0, input_tokens=0, output_tokens=0, cost_usd=0,
                     masked_count=0, masked_kinds="", fallback_used=False, attempts=0)
        with self._user_lock(user["id"]):
            limits = self._limits(user)
            over_requests = limits["requests_left_today"] <= 0
            if over_requests or limits["cost_used_today_usd"] >= user["daily_cost_limit_usd"]:
                reason = "request" if over_requests else "cost"
                self.storage.log_request(request_id=request_id, user_id=user["id"], status="rejected",
                                         http_status=429, error=f"daily {reason} limit reached", **empty)
                return 429, {"error": f"Daily {reason} limit reached. It resets at midnight.",
                             "request_id": request_id, "limits": limits}
            row_id = self.storage.log_request(request_id=request_id, user_id=user["id"], status="pending",
                                              http_status=0, error="", **empty)

        # 4. Privacy shield
        shield = mask(prompt)

        # 5. Ask a provider, falling back if needed
        routed = self.router.route(shield.text, max_tokens, preferred=preferred, simulate_failure=set(simulate))
        latency_ms = round((time.perf_counter() - started) * 1000)
        attempts = [a.as_dict() for a in routed.attempts]
        fallback_used = routed.reply is not None and any(
            a.status == "failed" or a.detail.startswith("circuit breaker") for a in routed.attempts)

        if routed.reply is None:
            self.storage.finish_request(row_id, status="failed", http_status=502, latency_ms=latency_ms,
                                        masked_count=shield.total, masked_kinds=",".join(shield.counts),
                                        attempts=len(attempts), error="all providers failed")
            return 502, {"error": "All AI providers failed or are not configured. See attempts.",
                         "request_id": request_id, "attempts": attempts}

        # 6. Put personal data back, 7. record usage
        reply = routed.reply
        cost = estimate_cost_usd(routed.provider, reply.input_tokens, reply.output_tokens, self.settings.prices)
        self.storage.finish_request(row_id, provider=routed.provider, model=reply.model, status="ok",
                                    http_status=200, latency_ms=latency_ms, input_tokens=reply.input_tokens,
                                    output_tokens=reply.output_tokens, cost_usd=cost, masked_count=shield.total,
                                    masked_kinds=",".join(shield.counts), fallback_used=fallback_used,
                                    attempts=len(attempts))
        return 200, {
            "request_id": request_id,
            "reply": unmask(reply.text, shield.mapping),
            "provider": routed.provider,
            "model": reply.model,
            "fallback_used": fallback_used,
            "attempts": attempts,
            "privacy": {"masked_count": shield.total, "masked": shield.counts,
                        "prompt_sent_to_provider": shield.text},
            "usage": {"input_tokens": reply.input_tokens, "output_tokens": reply.output_tokens,
                      "estimated_cost_usd": cost},
            "latency_ms": latency_ms,
            "limits": self._limits(user),
        }
