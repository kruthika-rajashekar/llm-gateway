"""Cost estimate for one request, from the token counts the provider reports."""


def estimate_cost_usd(provider: str, input_tokens: int, output_tokens: int, prices: dict) -> float:
    """prices[provider] = (US dollars per 1M input tokens, US dollars per 1M output tokens)."""
    price_in, price_out = prices.get(provider, (0.0, 0.0))
    return round((input_tokens * price_in + output_tokens * price_out) / 1_000_000, 6)
