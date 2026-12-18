"""Token estimates and cost maths. Prices come from config/prices.json (placeholders)."""
from __future__ import annotations

import math


def estimate_tokens(text: str) -> int:
    """Rough estimate: 4 characters per token. Used only by the stub model.
    The Anthropic adapter reports the token counts returned by the API instead."""
    return math.ceil(len(text) / 4) if text else 0


def cost_rows(usage_rows: list[dict], prices: dict[str, dict[str, float]]) -> list[dict]:
    """Add a cost to each (tenant, model) usage row. Rows with no model call cost 0."""
    out = []
    for row in usage_rows:
        price = prices.get(row["model"]) or prices["default"]
        cost = (row["input_tokens"] * price["input_per_million"]
                + row["output_tokens"] * price["output_per_million"]) / 1_000_000
        out.append({**row, "tokens_estimated": bool(row["tokens_estimated"]),
                    "model": row["model"] or "(no model call)", "cost": round(cost, 6)})
    return out
