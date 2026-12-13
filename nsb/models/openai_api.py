"""OpenAI and OpenRouter adapters (paid; never constructed without --yes).

OpenRouter speaks the OpenAI wire format. `openrouter-base:` uses the text completions endpoint
so base (non-instruct) models get the few-shot completion prompt, like local base models.

API keys come from the key file (`nsb.keys`) when a batch of samples starts, never from the
environment, and are not kept between calls (user rule, 2026-12-11).

OpenRouter may route one model id to different providers (and quantizations). To pin one, put
`extra_body: {provider: {order: [...], allow_fallbacks: false}}` in the model's YAML options.

Sampling: by default no sampling parameter is sent (Crowd-Default: the provider's own defaults).
Only a fixed-temperature experiment (`--temperature T`) sends `temperature` (and, on OpenRouter,
`top_p: 1.0`, so no provider's own nucleus default applies).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, ClassVar

from nsb.keys import api_key
from nsb.models.base import PROVIDER_DEFAULT, ModelAdapter, Prompt, cut_at_stop, sdk_version

OPENROUTER_URL = "https://openrouter.ai/api/v1"


class _OpenAIBase(ModelAdapter):
    paid = True
    base_url: str | None = None
    key_env = "OPENAI_API_KEY"

    def __init__(
        self,
        name: str,
        *,
        concurrency: int = 8,
        extra_body: dict[str, Any] | None = None,
        client=None,
        **kw,
    ) -> None:
        super().__init__(name, **kw)
        self._client = client  # injected (tests) only; real clients are made per call, see client
        self._openai = None  # the SDK's OpenAI class, imported on first use
        self.concurrency = max(1, int(concurrency))
        self.extra_body = extra_body or None

    def new_client(self):
        """A client holding the key read just now from the key file (not the environment)."""
        if self._openai is None:
            from openai import OpenAI  # optional dependency: `uv sync --extra api`

            self._openai = OpenAI
        return self._openai(base_url=self.base_url, api_key=api_key(self.key_env))

    @property
    def client(self):
        """The injected client, else a fresh one (nothing cached; see the module docstring)."""
        return self._client if self._client is not None else self.new_client()

    def _check(self, choice, text: str | None) -> str:
        if getattr(choice, "finish_reason", None) == "length":
            self.sample_stats["truncated"] += 1
        if getattr(choice, "finish_reason", None) == "content_filter":
            self.sample_stats["refused"] += 1
        if not (text or "").strip():
            self.sample_stats["empty"] += 1
        return text or ""

    def _record(self, resp) -> None:
        usage = getattr(resp, "usage", None)
        self._add_usage(getattr(usage, "prompt_tokens", 0), getattr(usage, "completion_tokens", 0))

    def _many(self, fn, n: int) -> list[str]:
        if self.concurrency == 1 or n == 1:
            return [fn() for _ in range(n)]
        with ThreadPoolExecutor(max_workers=min(self.concurrency, n)) as pool:
            return list(pool.map(lambda _: fn(), range(n)))

    def _extra(self) -> dict[str, Any]:
        return {"extra_body": self.extra_body} if self.extra_body else {}

    # sampling parameters an experiment sends besides temperature (none by default)
    experiment_params: ClassVar[dict[str, Any]] = {}

    def _sampling_params(self, temperature: float | None) -> dict[str, Any]:
        """Nothing at default sampling; the experiment's parameters otherwise."""
        if temperature is None:
            return {}
        return {"temperature": float(temperature), **self.experiment_params}

    def sampling(self, temperature: float | None) -> dict[str, Any]:
        rec: dict[str, Any] = {
            "policy": "default" if temperature is None else "temperature",
            "params_sent": self._sampling_params(temperature),
            "sdk": sdk_version("openai"),
        }
        if temperature is None:
            rec["source"] = PROVIDER_DEFAULT
        if self.extra_body:
            rec["extra_body"] = self.extra_body
        return rec


class OpenAIChatModel(_OpenAIBase):
    """OpenAI: one request with n=k choices."""

    kind = "chat"

    def generate(self, prompt: Prompt, n: int, temperature: float | None) -> list[str]:
        client = self.client
        resp = client.chat.completions.create(
            model=self.name,
            messages=prompt.chat_messages(),
            n=n,
            max_completion_tokens=prompt.chat_max_tokens,
            **self._sampling_params(temperature),
            **self._extra(),
        )
        self._record(resp)
        out = [self._check(c, c.message.content) for c in resp.choices]
        if len(out) != n:
            raise RuntimeError(f"{self.name}: asked for {n} choices, got {len(out)}")
        return out


class OpenRouterChatModel(_OpenAIBase):
    """OpenRouter chat: one request per sample (not every provider honours n>1)."""

    kind = "chat"
    base_url = OPENROUTER_URL
    key_env = "OPENROUTER_API_KEY"
    experiment_params: ClassVar[dict[str, Any]] = {"top_p": 1.0}

    def generate(self, prompt: Prompt, n: int, temperature: float | None) -> list[str]:
        client = self.client

        def one() -> str:
            resp = client.chat.completions.create(
                model=self.name,
                messages=prompt.chat_messages(),
                max_tokens=prompt.chat_max_tokens,
                **self._sampling_params(temperature),
                **self._extra(),
            )
            self._record(resp)
            return self._check(resp.choices[0], resp.choices[0].message.content)

        return self._many(one, n)


class OpenRouterBaseModel(_OpenAIBase):
    """OpenRouter text completions for base models: the few-shot document prompt."""

    kind = "completion"
    base_url = OPENROUTER_URL
    key_env = "OPENROUTER_API_KEY"
    experiment_params: ClassVar[dict[str, Any]] = {"top_p": 1.0}

    def generate(self, prompt: Prompt, n: int, temperature: float | None) -> list[str]:
        client = self.client

        def one() -> str:
            resp = client.completions.create(
                model=self.name,
                prompt=prompt.text,
                max_tokens=prompt.max_tokens,
                stop=list(prompt.stop) or None,
                **self._sampling_params(temperature),
                **self._extra(),
            )
            self._record(resp)
            text = self._check(resp.choices[0], resp.choices[0].text)
            return cut_at_stop(text, prompt.stop)[0]

        return self._many(one, n)
