"""Local open models from the Hugging Face Hub: the base-vs-instruct comparison.

    hf-base:<repo>        transformers, few-shot completion prompt, no chat template
    hf-instruct:<repo>    transformers, the tokenizer's chat template
    vllm-base:<repo>      same, served by vLLM (Linux + CUDA; much faster for K=20)
    vllm-instruct:<repo>

Both backends decode identically (NEUTRAL_SAMPLING): temperature T, nothing else. Instruct
checkpoints ship generation_config.json defaults (Llama-3.1-Instruct: top_p 0.9, T 0.6;
Qwen2.5-Instruct: top_p 0.8, top_k 20, repetition_penalty 1.05) that would otherwise silently
apply to the instruct model only and confound the comparison, so they are overridden.

Prompts are tokenized once, here, so both backends see the same token ids: completion text gets
the tokenizer's BOS (if it has one); chat text already contains it from the template, so no
second BOS is added.

Llama 3.1 is gated: accept the license on huggingface.co and set HF_TOKEN. Qwen2.5 is not gated.
Install: `uv sync --extra local --extra draw` (transformers + torch); vLLM: `pip install vllm`
on the GPU machine.
"""

from __future__ import annotations

from typing import Any

from nsb.models.base import ModelAdapter, Prompt, cut_at_stop

# No truncation, no penalties. (vLLM and transformers both treat top_k=0 as "disabled".)
NEUTRAL_SAMPLING: dict[str, Any] = {
    "top_p": 1.0,
    "top_k": 0,
    "min_p": 0.0,
    "repetition_penalty": 1.0,
}


def encode_prompt(tokenizer, prompt: Prompt, chat: bool) -> list[int]:
    # `.encode` (not `tokenizer(...)`) so mlx-lm's TokenizerWrapper works too.
    if not chat:
        return list(tokenizer.encode(prompt.text, add_special_tokens=True))
    text = tokenizer.apply_chat_template(
        prompt.chat_messages(), add_generation_prompt=True, tokenize=False
    )
    return list(tokenizer.encode(text, add_special_tokens=False))


def _limits(prompt: Prompt, chat: bool) -> tuple[tuple[str, ...], int]:
    """(stop strings, max new tokens). Chat models end on EOS; base models on the stop string."""
    return ((), prompt.chat_max_tokens) if chat else (prompt.stop, prompt.max_tokens)


class HFModel(ModelAdapter):
    supports_loglik = True

    def __init__(
        self,
        name: str,
        *,
        chat: bool,
        dtype: str = "auto",
        device: str | None = None,
        revision: str | None = None,
        **kw,
    ) -> None:
        super().__init__(name, **kw)
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        self.kind = "chat" if chat else "completion"  # type: ignore[misc]
        self.chat = chat
        self._torch = torch
        if device is None:
            device = (
                "cuda"
                if torch.cuda.is_available()
                else "mps"
                if torch.backends.mps.is_available()
                else "cpu"
            )
        self.device = device
        self.tokenizer = AutoTokenizer.from_pretrained(name, revision=revision)
        torch_dtype = dtype if dtype == "auto" else getattr(torch, dtype)
        self.model = AutoModelForCausalLM.from_pretrained(
            name, revision=revision, dtype=torch_dtype
        )
        self.model.to(device).eval()
        self.pad_id = self.tokenizer.pad_token_id
        if self.pad_id is None:
            self.pad_id = self.tokenizer.eos_token_id

    def generation_kwargs(self, prompt: Prompt, n: int, temperature: float) -> dict[str, Any]:
        stops, max_new = _limits(prompt, self.chat)
        kw: dict[str, Any] = {
            "max_new_tokens": max_new,
            "num_return_sequences": n,
            "pad_token_id": self.pad_id,
            "num_beams": 1,
        }
        if temperature > 0:
            kw.update(do_sample=True, temperature=temperature, **NEUTRAL_SAMPLING)
        else:
            kw.update(do_sample=False)
        if stops:
            kw.update(stop_strings=list(stops), tokenizer=self.tokenizer)
        return kw

    def generate(self, prompt: Prompt, n: int, temperature: float) -> list[str]:
        torch = self._torch
        ids = encode_prompt(self.tokenizer, prompt, self.chat)
        input_ids = torch.tensor([ids], device=self.device)
        with torch.no_grad():
            out = self.model.generate(
                input_ids,
                attention_mask=torch.ones_like(input_ids),
                **self.generation_kwargs(prompt, n, temperature),
            )
        texts = self.tokenizer.batch_decode(out[:, len(ids) :], skip_special_tokens=True)
        stops, _ = _limits(prompt, self.chat)
        return [cut_at_stop(t, stops)[0] for t in texts]

    def loglik(self, prompt: Prompt, continuation: str) -> float | None:
        """Teacher-forced log P(continuation | prompt), on the same token ids as generation."""
        torch = self._torch
        ids = encode_prompt(self.tokenizer, prompt, self.chat)
        cont = list(self.tokenizer.encode(continuation, add_special_tokens=False))
        if not cont:
            return None
        x = torch.tensor([ids + cont], device=self.device)
        with torch.no_grad():
            logits = self.model(x).logits[0, :-1].float()
        logp = torch.log_softmax(logits, dim=-1)
        lp = logp.gather(1, x[0, 1:][:, None])[:, 0]
        return float(lp[len(ids) - 1 :].sum())


class VLLMModel(ModelAdapter):
    supports_loglik = True

    def __init__(
        self,
        name: str,
        *,
        chat: bool,
        dtype: str = "auto",
        revision: str | None = None,
        gpu_memory_utilization: float = 0.9,
        max_model_len: int | None = None,
        tensor_parallel_size: int = 1,
        **kw,
    ) -> None:
        super().__init__(name, **kw)
        from vllm import LLM  # optional: `pip install vllm` (Linux + CUDA)

        self.kind = "chat" if chat else "completion"  # type: ignore[misc]
        self.chat = chat
        llm_kw: dict[str, Any] = {
            "model": name,
            "dtype": dtype,
            "revision": revision,
            "gpu_memory_utilization": gpu_memory_utilization,
            "tensor_parallel_size": tensor_parallel_size,
            # Ignore the checkpoint's generation_config.json; NEUTRAL_SAMPLING is the only policy.
            "generation_config": "vllm",
        }
        if max_model_len:
            llm_kw["max_model_len"] = max_model_len
        self.llm = LLM(**llm_kw)
        self.tokenizer = self.llm.get_tokenizer()

    def sampling_params(self, prompt: Prompt, n: int, temperature: float):
        from vllm import SamplingParams

        stops, max_new = _limits(prompt, self.chat)
        return SamplingParams(
            n=n,
            temperature=temperature,
            presence_penalty=0.0,
            frequency_penalty=0.0,
            max_tokens=max_new,
            stop=list(stops) or None,
            **NEUTRAL_SAMPLING,
        )

    def generate(self, prompt: Prompt, n: int, temperature: float) -> list[str]:
        ids = encode_prompt(self.tokenizer, prompt, self.chat)
        outs = self.llm.generate(
            [{"prompt_token_ids": ids}],
            self.sampling_params(prompt, n, temperature),
            use_tqdm=False,
        )
        stops, _ = _limits(prompt, self.chat)
        return [cut_at_stop(o.text, stops)[0] for o in outs[0].outputs]

    def loglik(self, prompt: Prompt, continuation: str) -> float | None:
        """log P(continuation | prompt) from vLLM's prompt logprobs."""
        from vllm import SamplingParams

        ids = encode_prompt(self.tokenizer, prompt, self.chat)
        cont = list(self.tokenizer.encode(continuation, add_special_tokens=False))
        if not cont:
            return None
        full = ids + cont
        out = self.llm.generate(
            [{"prompt_token_ids": full}],
            SamplingParams(max_tokens=1, prompt_logprobs=0, temperature=1.0),
            use_tqdm=False,
        )
        plp = out[0].prompt_logprobs
        return float(sum(plp[i][full[i]].logprob for i in range(len(ids), len(full))))
