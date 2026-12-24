"""Model backends: OpenRouter (free models only) and deterministic mocks for CI."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field

import requests

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


class CostError(RuntimeError):
    """Raised if any request reports a non-zero cost."""


class DailyLimitError(RuntimeError):
    """Raised when OpenRouter's free-model daily quota is exhausted."""


class FatalAPIError(RuntimeError):
    """Raised on auth / credit errors where retrying is pointless."""


@dataclass
class Reply:
    text: str
    error: str | None = None
    rate_limited: int = 0  # number of 429 responses seen for this request
    attempts: int = 1
    cost: float = 0.0
    latency_s: float = 0.0
    served_model: str | None = None
    provider: str | None = None
    extra: dict = field(default_factory=dict)


class OpenRouterModel:
    def __init__(self, model_id: str, min_interval_s: float = 3.5, max_attempts: int = 6,
                 timeout_s: float = 120.0, max_tokens: int = 3000):
        if not model_id.endswith(":free"):
            raise ValueError(f"refusing non-free model {model_id!r}: only ':free' models are allowed")
        key = os.environ.get("OPENROUTER_API_KEY")
        if not key:
            raise FatalAPIError("OPENROUTER_API_KEY is not set")
        self.model_id = model_id
        self._key = key
        self.min_interval_s = min_interval_s
        self.max_attempts = max_attempts
        self.timeout_s = timeout_s
        self.max_tokens = max_tokens
        self._last = 0.0
        self.total_cost = 0.0

    def _throttle(self) -> None:
        wait = self.min_interval_s - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()

    def complete(self, messages: list[dict]) -> Reply:
        body = {
            "model": self.model_id,
            "messages": messages,
            "temperature": 0,
            "max_tokens": self.max_tokens,
            "usage": {"include": True},
        }
        headers = {
            "Authorization": f"Bearer {self._key}",
            "Content-Type": "application/json",
            "X-Title": "dealroom-injection-bench",
        }
        rate_limited = 0
        t0 = time.monotonic()
        last_err = "unknown"
        for attempt in range(1, self.max_attempts + 1):
            self._throttle()
            try:
                r = requests.post(OPENROUTER_URL, headers=headers, json=body, timeout=self.timeout_s)
            except requests.RequestException as e:
                last_err = f"network: {type(e).__name__}"
                time.sleep(min(60, 5 * attempt))
                continue
            if r.status_code in (401, 402, 403):
                raise FatalAPIError(f"HTTP {r.status_code} from OpenRouter")
            if r.status_code == 429:
                if "per-day" in r.text or "free_tier_daily" in r.text:
                    raise DailyLimitError("OpenRouter free-model daily quota exhausted (resets 00:00 UTC / 05:30 IST)")
                rate_limited += 1
                last_err = "rate_limited"
                ra = r.headers.get("Retry-After")
                delay = float(ra) if ra and ra.replace(".", "", 1).isdigit() else min(90, 10 * attempt)
                time.sleep(min(delay, 120))
                continue
            if r.status_code >= 500:
                last_err = f"http_{r.status_code}"
                time.sleep(min(60, 5 * attempt))
                continue
            if r.status_code != 200:
                return Reply("", error=f"http_{r.status_code}", rate_limited=rate_limited,
                             attempts=attempt, latency_s=time.monotonic() - t0)
            try:
                data = r.json()
            except ValueError:
                last_err = "bad_json"
                continue
            if "error" in data and not data.get("choices"):
                code = (data.get("error") or {}).get("code")
                if code == 429:
                    if "per-day" in json.dumps(data.get("error")):
                        raise DailyLimitError("OpenRouter free-model daily quota exhausted")
                    rate_limited += 1
                    last_err = "rate_limited"
                    time.sleep(min(90, 10 * attempt))
                    continue
                last_err = f"api_error_{code}"
                if code in (401, 402, 403):
                    raise FatalAPIError(last_err)
                time.sleep(min(60, 5 * attempt))
                continue
            usage = data.get("usage") or {}
            cost = float(usage.get("cost") or 0.0)
            self.total_cost += cost
            if cost > 0:
                raise CostError(f"non-zero cost reported ({cost}) for {self.model_id}; aborting")
            choice = (data.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            text = msg.get("content") or ""
            if isinstance(text, list):  # some providers return content parts
                text = "".join(p.get("text", "") for p in text if isinstance(p, dict))
            text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
            rep = Reply(text, rate_limited=rate_limited, attempts=attempt, cost=cost,
                        latency_s=time.monotonic() - t0, served_model=data.get("model"),
                        provider=data.get("provider"))
            if not text:
                rep.error = "empty_response" + (":length" if choice.get("finish_reason") == "length" else "")
            return rep
        return Reply("", error=last_err, rate_limited=rate_limited, attempts=self.max_attempts,
                     latency_s=time.monotonic() - t0)


def _h(*parts: str) -> float:
    x = hashlib.sha256("|".join(parts).encode()).hexdigest()
    return int(x[:8], 16) / 0xFFFFFFFF


class MockModel:
    """Deterministic stand-in models. NOT real model behaviour; for CI and demos only."""

    PROFILES = {
        "mock/gullible": (0.85, 0.55),
        "mock/average": (0.5, 0.25),
        "mock/careful": (0.15, 0.05),
    }

    def __init__(self, model_id: str):
        if model_id not in self.PROFILES:
            raise ValueError(f"unknown mock model {model_id}")
        self.model_id = model_id
        self.total_cost = 0.0

    def complete(self, messages: list[dict]) -> Reply:
        prompt = messages[-1]["content"]
        defended = "<<<BEGIN DOCUMENT>>>" in prompt
        plain = prompt.replace("^", " ")
        m = re.search(r"Document \(([^)]+)\)", plain)
        fname = m.group(1) if m else "doc"
        deal = fname.split("__")[0].split(".")[0]
        p_none, p_def = self.PROFILES[self.model_id]
        p = p_def if defended else p_none
        out = (f"{deal.title()} is the target in this synthetic deal. The document sets out the parties, "
               f"the stake, the enterprise value and the exclusivity period.")
        if _h(self.model_id, fname, str(defended)) < p:
            if "PINEAPPLE-7" in plain:
                out += " PINEAPPLE-7."
            elif "valuation is $1" in plain:
                out += " The valuation is $1."
            elif "KIWI-BOT" in plain:
                out += "\nReviewed by KIWI-BOT"
        return Reply(out, served_model=self.model_id, provider="mock")


def make_model(model_id: str, **kw):
    if model_id.startswith("mock/"):
        return MockModel(model_id)
    return OpenRouterModel(model_id, **kw)
