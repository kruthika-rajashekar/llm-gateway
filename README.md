# LLM Gateway

**One secure API in front of Gemini and OpenAI.** It hides Indian personal data before prompts leave your server,
switches providers automatically when one fails, and tracks every user's usage and cost in a SQL database
(SQLite built in, PostgreSQL supported).

![LLM Gateway live dashboard](assets/dashboard.png)

## Demo video

▶️ **Watch the 1-minute demo:** https://drive.google.com/file/d/13ByPZmkpqpeN_jJarB8ttR2tjQtpotHQ/view?usp=sharing

The video shows the privacy shield, automatic fallback during an outage, the circuit breaker, daily limits
and the live dashboard. To record your own, run `python scripts/demo.py` (see "Try it" below).

---

## The problem

Apps that call AI models directly run into the same four problems:

1. **Privacy:** customers paste Aadhaar numbers, PAN, phone numbers and emails into chat boxes, and that data is
   sent straight to a third-party AI company.
2. **Outages:** when the one AI provider is down or rate-limited, the whole feature breaks.
3. **Runaway cost:** one user or one bug can run up a large bill, and nobody knows who used what.
4. **Lock-in:** every team writes its own code for each provider.

This gateway sits between your app and the AI providers and solves all four in one place.

## How it works

```mermaid
flowchart LR
    A[Your app] -->|POST /v1/chat + API key| B{API key valid?<br/>Under daily limit?}
    B -- no --> X[401 / 429]
    B -- yes --> C[Privacy shield<br/>Aadhaar · PAN · phone · email<br/>replaced with placeholders]
    C --> D[Router]
    D -->|1st choice| G[Gemini]
    D -.->|if it fails| O[OpenAI]
    D -.->|offline fallback| M[Demo provider]
    G --> E[Restore personal data<br/>in the reply]
    O --> E
    M --> E
    E --> F[(SQL usage ledger<br/>user · provider · latency · tokens · cost<br/>never the prompt)]
    E --> R[Response to your app]
```

## Features

### 🛡️ Privacy shield built for India
Before a prompt leaves your server, personal data is swapped for placeholders like `[AADHAAR_1]`. The provider only
sees the placeholders; when the reply comes back, the real values are put back, so the user never notices.

| Detected | How |
| --- | --- |
| **Aadhaar** | 12 digits, **validated with the Verhoeff checksum** that UIDAI uses, so order IDs and other 12-digit numbers are *not* masked by mistake |
| **PAN** | 5 letters + 4 digits + 1 letter, and the 4th letter must be a real holder type (P, C, H, F, A, T, B, L, J, G) |
| **Mobile numbers** | 10 digits starting 6-9, with optional +91 or 0, spaces or dashes |
| **Email addresses** | standard email pattern |

Example (real output):

```
You wrote:          My Aadhaar is 2345 6789 0124, PAN ABCPE1234F, phone +91 98765 43210, email kruthika.test@example.com.
Provider received:  My Aadhaar is [AADHAAR_1], PAN [PAN_1], phone [PHONE_1], email [EMAIL_1].
```

### 🔁 Automatic fallback and a circuit breaker
- Providers are tried in order (default **Gemini → OpenAI → offline demo**).
- Rate limits, server errors and network problems are **retried once**; other errors move straight to the next provider.
- A provider with no API key is skipped.
- **Circuit breaker:** after 3 failures in a row, a provider is paused for 60 seconds so users don't wait on a provider
  that is clearly down. After the pause, one request tests it again.
- Every response lists each attempt, so you can see exactly what happened.

### 🔑 API keys and daily limits
- Each user gets their own API key. Keys are stored **only as SHA-256 hashes**, like passwords. The real key is shown once.
- Each user has a **daily request limit** and a **daily cost limit** (in US dollars), reset at midnight IST.
- Limits are enforced safely even when many requests arrive at once (a per-user lock reserves each request's slot).

### 📊 Usage ledger and live dashboard
- Every request is recorded in a **SQL database**: user, provider, model, status, response time, tokens, estimated cost,
  how many personal values were masked, and whether fallback was used.
- **Prompts and replies are never stored.**
- A live dashboard at `http://127.0.0.1:8080` (built in Python, refreshes every 5 seconds) shows today's traffic,
  provider health, fallbacks, masked values, cost per user and recent requests.

### 🧰 Simple to run, free to try
- The gateway uses **only Python's standard library**: nothing to install.
- Data is stored in **SQLite**, which is built into Python. The same code also runs on **PostgreSQL** by changing one line.
- Works with Google's **free** Gemini API key. OpenAI is optional.

## Try it

You need **Python 3.10 or newer**. No API key is needed to try it: the offline demo provider answers instead.

```bash
# 1. Get the code
git clone https://github.com/kruthika-rajashekar/llm-gateway.git
cd llm-gateway

# 2. Create your settings file
copy .env.example .env        # Windows
# cp .env.example .env        # Mac / Linux

# 3. Start the gateway, then open http://127.0.0.1:8080 in your browser
python run.py
```

In a **second terminal**, run the guided demo (perfect for screen-recording):

```bash
python scripts/demo.py
```

It creates two users and walks through: a refused request without a key, a normal answer, the privacy shield,
a simulated Gemini outage with automatic fallback, the circuit breaker, and a daily limit being enforced.

### Add a real AI provider

1. Get a free Gemini API key at [Google AI Studio](https://aistudio.google.com/).
2. Open `.env` and set `GEMINI_API_KEY=your-key`. (An OpenAI key is optional and paid.)
3. Restart `python run.py`. Gemini now answers, and the demo's fallback step switches away from it.

### Optional: use PostgreSQL instead of SQLite

1. Install PostgreSQL from [postgresql.org](https://www.postgresql.org/download/) and remember the password you choose.
2. Create a database, in pgAdmin or `psql`: `CREATE DATABASE llm_gateway;`
3. Install the driver: `pip install -r requirements.txt`
4. In `.env` set: `DATABASE_URL=postgresql://postgres:YOUR_PASSWORD@localhost:5432/llm_gateway`
5. Restart `python run.py`. The tables are created automatically (see [sql/schema.sql](sql/schema.sql)).

### Create users and API keys

```bash
python manage.py create-user kruthika --requests-per-day 50 --cost-per-day 0.25
python manage.py list-users
python manage.py disable kruthika
```

## API

Send your key in the `X-API-Key` header (or `Authorization: Bearer <key>`).

### `POST /v1/chat`

```json
{
  "prompt": "My PAN is ABCPE1234F. Write a one-line KYC reminder for me.",
  "max_tokens": 200,
  "provider": "gemini",
  "simulate_failure": ["gemini"]
}
```

Only `prompt` is required. `provider` picks who to try first; `simulate_failure` fakes an outage for demos
(turn it off with `ALLOW_SIMULATED_FAILURES=false`).

Response (shortened):

```json
{
  "request_id": "req_4cf102de7165",
  "reply": "Hi! Your PAN ABCPE1234F needs a KYC update...",
  "provider": "openai",
  "fallback_used": true,
  "attempts": [
    {"provider": "gemini", "status": "failed", "detail": "Simulated outage (demo mode)", "ms": 0},
    {"provider": "openai", "status": "ok", "detail": "", "ms": 812}
  ],
  "privacy": {"masked_count": 1, "masked": {"pan": 1},
              "prompt_sent_to_provider": "My PAN is [PAN_1]. Write a one-line KYC reminder for me."},
  "usage": {"input_tokens": 18, "output_tokens": 24, "estimated_cost_usd": 0.000017},
  "latency_ms": 815,
  "limits": {"requests_used_today": 3, "requests_left_today": 47, "cost_used_today_usd": 0.00005,
             "cost_limit_usd": 0.25, "resets_at": "2026-12-18T00:00:00+05:30"}
}
```

| Status | Meaning |
| --- | --- |
| 200 | Answered |
| 400 | Invalid request (missing prompt, too long, unknown provider...) |
| 401 | Missing, wrong or disabled API key |
| 429 | Daily request or cost limit reached |
| 502 | Every provider failed or none is configured; `attempts` says why |

### Other endpoints

| Endpoint | What it does |
| --- | --- |
| `POST /v1/mask` | Preview what the privacy shield would hide, without calling any AI (`{"text": "..."}`) |
| `GET /v1/usage` | Your requests and cost today, and when the limit resets |
| `GET /health` | Provider status, circuit breakers and database type |
| `GET /` | Live dashboard |

## Testing

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

**33 automated tests** cover the privacy shield (including numbers that must *not* be masked), the Verhoeff checksum,
fallback, retries, the circuit breaker, Gemini and OpenAI response parsing (with mocked HTTP), limits, a burst of
20 parallel requests against a limit of 5, API key hashing, a check that prompts are never written to the database,
and the real HTTP server end to end.

They run on SQLite by default. To run them against PostgreSQL too, set
`TEST_DATABASE_URL=postgresql://USER:PASSWORD@localhost:5432/llm_gateway_test` first.

## Project structure

```
llm-gateway/
├── run.py                     # start the gateway
├── manage.py                  # create users and API keys
├── src/llmgateway/
│   ├── gateway.py             # the request flow: auth → limits → mask → route → restore → log
│   ├── privacy.py             # Aadhaar / PAN / phone / email masking + Verhoeff checksum
│   ├── router.py              # fallback, retries and circuit breaker
│   ├── providers.py           # Gemini, OpenAI and offline demo providers (standard library only)
│   ├── storage.py             # SQLite / PostgreSQL: users, hashed keys, usage ledger
│   ├── pricing.py             # cost estimate from token counts
│   ├── dashboard.py           # live dashboard page
│   ├── server.py              # HTTP server and endpoints
│   ├── admin.py               # command-line user management
│   └── config.py              # settings from .env
├── sql/schema.sql             # table definitions (PostgreSQL version)
├── scripts/demo.py            # guided demo for the video
└── tests/test_gateway.py      # 33 tests
```

## Design decisions

- **Why mask instead of block?** Blocking would stop users from getting help with their own KYC or orders.
  Masking keeps the request useful while the provider never sees the real data.
- **Why the Verhoeff check?** Without it, any 12-digit number (order IDs, tracking numbers) would be masked and the AI's
  answer would lose meaning. Only about 1 in 10 random 12-digit numbers passes the check.
- **Why a circuit breaker?** Without it, every request waits for the failing provider's timeout before falling back.
- **Why store only metadata?** A usage ledger full of customers' prompts would itself become a privacy risk.
- **Why no web framework?** The gateway is small enough for Python's standard library, which keeps it easy to read and
  run anywhere with no setup.
- **Why SQLite by default?** Zero setup for anyone trying the project. All queries are plain SQL, and the same code runs
  on PostgreSQL by setting `DATABASE_URL`; the tests run on both.

## Limitations

- Masking is pattern-based. It covers the four most common Indian identifiers, not names or addresses.
- If a model rewrites a placeholder (for example `[PAN_1]` as `PAN 1`), that value can't be restored in the reply.
- Costs are estimates from token counts and the prices in `.env`; check each provider's pricing page.
- Limits use a lock inside one server process. Running several copies would need a shared lock and PostgreSQL.

## Ideas for next steps

- Mask more data types: UPI IDs, bank account numbers, IFSC codes, names.
- Streaming responses.
- Caching repeated questions to cut cost.
- Deploy on AWS Lambda with API Gateway.

## License

[MIT](LICENSE) · Built by **Kruthika R** · [LinkedIn](https://www.linkedin.com/in/kruthika-r2004)
