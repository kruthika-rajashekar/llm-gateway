"""A guided tour of the gateway, ideal for recording your demo video.

1. Start the server in one terminal:   python run.py
2. Run this in a second terminal:      python scripts/demo.py
3. Keep the dashboard open in your browser: http://127.0.0.1:8080

It creates two demo users, then shows: a normal answer, the privacy shield,
automatic fallback during a (simulated) outage, the circuit breaker, and a
daily limit being enforced.
"""

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from llmgateway.config import get_settings  # noqa: E402
from llmgateway.storage import Storage  # noqa: E402

SETTINGS = get_settings()
BASE = f"http://{SETTINGS.host}:{SETTINGS.port}"
PAUSE = 1.5


def call(method: str, path: str, key: str | None = None, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", **({"X-API-Key": key} if key else {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def title(text: str) -> None:
    print("\n" + "=" * 72 + f"\n{text}\n" + "=" * 72)
    time.sleep(PAUSE)


def show_attempts(resp: dict) -> None:
    for a in resp.get("attempts", []):
        mark = {"ok": "OK  ", "failed": "FAIL", "skipped": "SKIP"}[a["status"]]
        print(f"   {mark} {a['provider']:7} {a['ms']:>5} ms  {a['detail']}")


def main() -> None:
    try:
        call("GET", "/health")
    except urllib.error.URLError:
        sys.exit(f"The gateway is not running. Start it first with:  python run.py   (expected at {BASE})")

    storage = Storage(SETTINGS)
    stamp = time.strftime("%H%M%S")
    key = storage.create_user(f"demo-{stamp}", daily_request_limit=50, daily_cost_limit_usd=0.25)
    tiny_key = storage.create_user(f"trial-{stamp}", daily_request_limit=2, daily_cost_limit_usd=0.05)
    print(f"Created demo users demo-{stamp} (50 requests/day) and trial-{stamp} (2 requests/day).")

    title("1. No API key  ->  the gateway refuses")
    status, resp = call("POST", "/v1/chat", body={"prompt": "Hello"})
    print(f"   HTTP {status}: {resp['error']}")

    title("2. A normal question")
    status, resp = call("POST", "/v1/chat", key, {"prompt": "In one sentence, what is an API gateway?", "max_tokens": 120})
    print(f"   HTTP {status} - answered by {resp.get('provider')} in {resp.get('latency_ms')} ms")
    show_attempts(resp)
    print(f"   Reply: {resp.get('reply', resp.get('error'))[:300]}")

    title("3. Privacy shield: Aadhaar, PAN, phone and email never leave your server")
    prompt = ("Write a two-line reply to this customer. My Aadhaar is 2345 6789 0124, PAN ABCPE1234F, "
              "phone +91 98765 43210, email kruthika.test@example.com. Please update my KYC.")
    status, resp = call("POST", "/v1/chat", key, {"prompt": prompt, "max_tokens": 150})
    print(f"   You wrote:          {prompt}")
    print(f"   Provider received:  {resp['privacy']['prompt_sent_to_provider']}")
    print(f"   Masked: {resp['privacy']['masked']}")
    print(f"   Reply to you (real values restored): {resp['reply'][:300]}")

    title("4. Gemini goes down (simulated)  ->  automatic fallback")
    status, resp = call("POST", "/v1/chat", key, {"prompt": "Say hello in Kannada.", "max_tokens": 60,
                                                   "simulate_failure": ["gemini"]})
    print(f"   HTTP {status} - answered by {resp.get('provider')}, fallback used: {resp.get('fallback_used')}")
    show_attempts(resp)

    title("5. Gemini keeps failing  ->  circuit breaker pauses it")
    for i in range(SETTINGS.circuit_failure_threshold):
        call("POST", "/v1/chat", key, {"prompt": f"Ping {i}", "max_tokens": 20, "simulate_failure": ["gemini"]})
    status, resp = call("POST", "/v1/chat", key, {"prompt": "Are you there?", "max_tokens": 30})
    print("   After repeated failures, the gateway stops waiting for Gemini:")
    show_attempts(resp)
    _, health = call("GET", "/health")
    print(f"   Gemini circuit: {health['providers'].get('gemini', {}).get('circuit')}")

    title("6. Daily limits: the trial user can make only 2 requests")
    for i in range(1, 4):
        status, resp = call("POST", "/v1/chat", tiny_key, {"prompt": f"Question {i}", "max_tokens": 20})
        left = resp.get("limits", {}).get("requests_left_today")
        print(f"   Request {i}: HTTP {status}  " + (f"(requests left today: {left})" if status == 200 else resp["error"]))

    title("Done. Check the dashboard: " + BASE)
    status, usage = call("GET", "/v1/usage", key)
    print(f"   demo-{stamp} used {usage['requests_used_today']} requests today, "
          f"estimated cost ${usage['cost_used_today_usd']}")


if __name__ == "__main__":
    main()
