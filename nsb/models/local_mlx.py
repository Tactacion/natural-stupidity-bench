"""Local open models on Apple Silicon via mlx-lm (free; good for small base/instruct pairs).

    mlx-base:<hf repo>      few-shot completion prompt, no chat template (base model)
    mlx-instruct:<hf repo>  chat template applied (instruct model)

Same decoding policy as nsb/models/local_hf.py: temperature T, no top-p/top-k/min-p truncation,
and the same token ids (one BOS for completion text, none added on top of a chat template).
"""

from __future__ import annotations

from nsb.models.base import ModelAdapter, Prompt, cut_at_stop
from nsb.models.local_hf import _limits, encode_prompt


class MLXModel(ModelAdapter):
    def __init__(self, name: str, *, chat: bool, **kw) -> None:
        super().__init__(name, **kw)
        from mlx_lm import load  # optional dependency: `uv sync --extra local`

        self.kind = "chat" if chat else "completion"  # type: ignore[misc]
        self.chat = chat
        self.model, self.tokenizer = load(name)

    def generate(self, prompt: Prompt, n: int, temperature: float) -> list[str]:
        from mlx_lm import stream_generate
        from mlx_lm.sample_utils import make_sampler

        ids = encode_prompt(self.tokenizer, prompt, self.chat)
        sampler = make_sampler(temp=temperature, top_p=0.0, min_p=0.0, top_k=0)
        stops, max_new = _limits(prompt, self.chat)
        out: list[str] = []
        for _ in range(n):
            acc = ""
            for resp in stream_generate(
                self.model, self.tokenizer, ids, max_tokens=max_new, sampler=sampler
            ):
                acc += resp.text
                acc, hit = cut_at_stop(acc, stops)
                if hit:
                    break
            out.append(acc)
        return out
