"""Chooses which provider answers, and falls back when one fails.

For every request it tries the providers in order (for example Gemini, then OpenAI):
  * a provider without an API key is skipped
  * a provider whose circuit breaker is open is skipped (see below)
  * a retryable error (rate limit, server error, network) is retried once
  * any other error moves on to the next provider
Every attempt is recorded, so the response shows exactly what happened.

Circuit breaker: after N failures in a row, a provider is "switched off" for a
cool-down period, so users don't wait for a provider that is clearly down.
After the cool-down, one request is allowed through to test it again.
"""

import threading
import time
from dataclasses import dataclass, field

from .providers import ProviderError, ProviderReply


@dataclass
class Attempt:
    provider: str
    status: str            # "ok", "failed", "skipped"
    detail: str = ""
    ms: int = 0

    def as_dict(self) -> dict:
        return {"provider": self.provider, "status": self.status, "detail": self.detail, "ms": self.ms}


@dataclass
class RouteResult:
    reply: ProviderReply | None
    provider: str | None
    attempts: list = field(default_factory=list)

    @property
    def fallback_used(self) -> bool:
        return any(a.status == "failed" for a in self.attempts) and self.reply is not None


class CircuitBreaker:
    def __init__(self, threshold: int, cooldown_seconds: float, clock=time.monotonic):
        self.threshold, self.cooldown, self.clock = threshold, cooldown_seconds, clock
        self._failures: dict[str, int] = {}
        self._opened_at: dict[str, float] = {}
        self._lock = threading.Lock()

    def allow(self, name: str) -> bool:
        with self._lock:
            opened = self._opened_at.get(name)
            if opened is None:
                return True
            if self.clock() - opened >= self.cooldown:
                del self._opened_at[name]          # half-open: let one request test it
                self._failures[name] = self.threshold - 1
                return True
            return False

    def record_success(self, name: str) -> None:
        with self._lock:
            self._failures[name] = 0
            self._opened_at.pop(name, None)

    def record_failure(self, name: str) -> None:
        with self._lock:
            self._failures[name] = self._failures.get(name, 0) + 1
            if self._failures[name] >= self.threshold:
                self._opened_at[name] = self.clock()

    def state(self, name: str) -> str:
        with self._lock:
            opened = self._opened_at.get(name)
            if opened is None:
                return "closed"
            remaining = self.cooldown - (self.clock() - opened)
            return f"open (retry in {max(0, round(remaining))}s)"


class Router:
    def __init__(self, providers: dict, order: list, breaker: CircuitBreaker):
        self.providers, self.order, self.breaker = providers, order, breaker

    def route(self, prompt: str, max_tokens: int, preferred: str | None = None,
              simulate_failure: set | None = None) -> RouteResult:
        simulate_failure = simulate_failure or set()
        order = list(self.order)
        if preferred and preferred in self.providers:
            order = [preferred] + [p for p in order if p != preferred]
        result = RouteResult(reply=None, provider=None)

        for name in order:
            provider = self.providers.get(name)
            if provider is None:
                result.attempts.append(Attempt(name, "skipped", "unknown provider"))
                continue
            if not self.breaker.allow(name):
                result.attempts.append(Attempt(name, "skipped", f"circuit breaker {self.breaker.state(name)}"))
                continue
            # A simulated outage is tried even without an API key, so the demo works offline.
            if not provider.configured and name not in simulate_failure:
                result.attempts.append(Attempt(name, "skipped", "no API key set"))
                continue

            for try_number in (1, 2):
                started = time.perf_counter()
                try:
                    if name in simulate_failure:
                        raise ProviderError("Simulated outage (demo mode)", 503, retryable=False)
                    reply = provider.generate(prompt, max_tokens)
                except ProviderError as error:
                    ms = round((time.perf_counter() - started) * 1000)
                    if error.retryable and try_number == 1:
                        result.attempts.append(Attempt(name, "failed", f"{error} - retrying once", ms))
                        time.sleep(0.5)
                        continue
                    result.attempts.append(Attempt(name, "failed", str(error), ms))
                    self.breaker.record_failure(name)
                    break
                ms = round((time.perf_counter() - started) * 1000)
                result.attempts.append(Attempt(name, "ok", "", ms))
                self.breaker.record_success(name)
                result.reply, result.provider = reply, name
                return result
        return result
