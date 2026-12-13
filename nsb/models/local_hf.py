"""Local open models from the Hugging Face Hub: the base-vs-instruct comparison.

    hf-base:<repo>        transformers, few-shot completion prompt, no chat template
    hf-instruct:<repo>    transformers, the tokenizer's chat template
    vllm-base:<repo>      same, served by vLLM (Linux + CUDA; much faster for K=20)
    vllm-instruct:<repo>

Sampling (user decision, 2026-12-12). By default every model decodes with its OWN defaults
(Crowd-Default): the checkpoint's generation_config.json, read the way transformers'
`model.generate()` reads it (a field it leaves unset takes transformers' default:
LIBRARY_DEFAULTS). Instruct checkpoints usually ship sampling defaults (Llama-3.1-Instruct: T 0.6,
top_p 0.9; Qwen2.5-Instruct: T 0.7, top_p 0.8, top_k 20, repetition_penalty 1.05); base
checkpoints often decode greedily (Qwen2.5 base: do_sample false), and then K samples are K
copies of one answer, which the result flags. The settings are resolved once (`default_sampling`)
and passed explicitly, so transformers, vLLM and mlx-lm decode alike, and every result records
them. A conversion that dropped the file (mlx-community repos) takes `generation_config: <source
repo or dir>` in its options.

`--temperature T` is an explicit experiment instead: temperature T and nothing else
(NEUTRAL_SAMPLING), identical decoding for base and instruct models.

Prompts are tokenized once, here, so both backends see the same token ids: completion text gets
the tokenizer's BOS (if it has one); chat text already contains it from the template, so no
second BOS is added.

Llama 3.1 is gated: accept the license on huggingface.co and set HF_TOKEN. Qwen2.5 is not gated.
Install: `uv sync --extra local --extra draw` (transformers + torch); vLLM: `pip install vllm`
on the GPU machine.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import cached_property
from pathlib import Path
from typing import Any

from nsb.models.base import ModelAdapter, Prompt, cut_at_stop

# The experiment's decoding: no truncation, no penalties. (vLLM and transformers both treat
# top_k=0 as "disabled".)
NEUTRAL_SAMPLING: dict[str, Any] = {
    "top_p": 1.0,
    "top_k": 0,
    "min_p": 0.0,
    "repetition_penalty": 1.0,
}

# What transformers' generate() uses for a field generation_config.json leaves unset
# (GenerationConfig._get_default_generation_params, transformers 5).
LIBRARY_DEFAULTS: dict[str, Any] = {
    "do_sample": False,
    "temperature": 1.0,
    "top_p": 1.0,
    "top_k": 50,
    "min_p": None,
    "repetition_penalty": 1.0,
}
GENERATION_CONFIG = "generation_config.json"


def read_generation_config(source: str, revision: str | None = None) -> tuple[dict, str | None]:
    """(a checkpoint's generation_config.json, where it was read) from a local directory or a
    Hub repo; ({}, None) if the checkpoint has none. Offline without a cached copy is an error,
    not "no file": guessing greedy decoding there would silently change the samples."""
    local = Path(source).expanduser()
    if local.is_dir():
        f = local / GENERATION_CONFIG
        return (json.loads(f.read_text()), str(f)) if f.is_file() else ({}, None)
    from huggingface_hub import hf_hub_download
    from huggingface_hub.errors import EntryNotFoundError, LocalEntryNotFoundError

    try:
        path = hf_hub_download(source, GENERATION_CONFIG, revision=revision)
    except LocalEntryNotFoundError as e:  # (a subclass of EntryNotFoundError: check it first)
        raise RuntimeError(
            f"{source}: can't read {GENERATION_CONFIG} offline and it isn't cached; it decides "
            "this model's default sampling. Fetch it once online."
        ) from e
    except EntryNotFoundError:
        return {}, None
    where = (
        f"{source}@{revision}/{GENERATION_CONFIG}" if revision else f"{source}/{GENERATION_CONFIG}"
    )
    return json.loads(Path(path).read_text()), where


def resolve_default_sampling(config: Mapping[str, Any]) -> dict[str, Any]:
    """A checkpoint's own decoding settings: each field from its generation_config, else
    transformers' default. do_sample false, or a temperature <= 0, is greedy decoding."""
    out = {
        k: config.get(k) if config.get(k) is not None else d for k, d in LIBRARY_DEFAULTS.items()
    }
    out["do_sample"] = bool(out["do_sample"]) and float(out["temperature"]) > 0
    for k in ("temperature", "top_p", "repetition_penalty"):
        out[k] = float(out[k])
    out["top_k"] = int(out["top_k"])
    out["min_p"] = None if out["min_p"] is None else float(out["min_p"])
    return out


class LocalSampling:
    """Default-sampling support shared by the local backends (transformers, vLLM, mlx-lm)."""

    name: str
    _gc_source: str | None = None  # option `generation_config`: where to read the defaults
    _gc_revision: str | None = None

    def _use_generation_config(self, source: str | None, revision: str | None) -> None:
        self._gc_source = source
        self._gc_revision = None if source else revision

    @cached_property
    def _generation_config(self) -> tuple[dict, str | None]:
        return read_generation_config(self._gc_source or self.name, self._gc_revision)

    @property
    def default_sampling(self) -> dict[str, Any]:
        return resolve_default_sampling(self._generation_config[0])

    def sampling(self, temperature: float | None) -> dict[str, Any]:
        if temperature is not None:
            neutral = {"temperature": float(temperature), **NEUTRAL_SAMPLING}
            return {"policy": "temperature", "params_sent": neutral, "greedy": temperature <= 0}
        cfg, where = self._generation_config
        resolved = self.default_sampling
        return {
            "policy": "default",
            "resolved": resolved,
            "source": where or f"no {GENERATION_CONFIG}: transformers' defaults",
            "from_file": sorted(k for k in LIBRARY_DEFAULTS if cfg.get(k) is not None),
            "greedy": not resolved["do_sample"],
        }

    def _decoding(self, temperature: float | None) -> dict[str, Any]:
        """Every setting the backends take, explicitly. temperature 0 is greedy decoding (which
        still applies a checkpoint's repetition penalty, as transformers does)."""
        if temperature is not None:
            return {"temperature": max(float(temperature), 0.0), **NEUTRAL_SAMPLING}
        d = self.default_sampling
        if not d["do_sample"]:
            return {
                **NEUTRAL_SAMPLING,
                "temperature": 0.0,
                "repetition_penalty": d["repetition_penalty"],
            }
        return {
            "temperature": d["temperature"],
            "top_p": d["top_p"],
            "top_k": d["top_k"],
            "min_p": d["min_p"] or 0.0,
            "repetition_penalty": d["repetition_penalty"],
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


class HFModel(LocalSampling, ModelAdapter):
    supports_loglik = True

    def __init__(
        self,
        name: str,
        *,
        chat: bool,
        dtype: str = "auto",
        device: str | None = None,
        revision: str | None = None,
        generation_config: str | None = None,
        **kw,
    ) -> None:
        super().__init__(name, **kw)
        self._use_generation_config(generation_config, revision)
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

    def generation_kwargs(
        self, prompt: Prompt, n: int, temperature: float | None
    ) -> dict[str, Any]:
        """Explicit settings for every field, so the checkpoint's generation_config can't add
        anything beyond what `sampling()` records. Greedy decoding draws one sequence."""
        stops, max_new = _limits(prompt, self.chat)
        decoding = self._decoding(temperature)
        greedy = decoding["temperature"] <= 0
        kw: dict[str, Any] = {
            "max_new_tokens": max_new,
            "num_return_sequences": 1 if greedy else n,
            "pad_token_id": self.pad_id,
            "num_beams": 1,
        }
        if greedy:
            kw.update(do_sample=False, repetition_penalty=decoding["repetition_penalty"])
        else:
            kw.update(do_sample=True, **decoding)
        if stops:
            kw.update(stop_strings=list(stops), tokenizer=self.tokenizer)
        return kw

    def generate(self, prompt: Prompt, n: int, temperature: float | None) -> list[str]:
        torch = self._torch
        ids = encode_prompt(self.tokenizer, prompt, self.chat)
        input_ids = torch.tensor([ids], device=self.device)
        kw = self.generation_kwargs(prompt, n, temperature)
        with torch.no_grad():
            out = self.model.generate(input_ids, attention_mask=torch.ones_like(input_ids), **kw)
        texts = self.tokenizer.batch_decode(out[:, len(ids) :], skip_special_tokens=True)
        stops, _ = _limits(prompt, self.chat)
        texts = [cut_at_stop(t, stops)[0] for t in texts]
        return texts * n if kw["num_return_sequences"] == 1 and n > 1 else texts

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


class VLLMModel(LocalSampling, ModelAdapter):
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
        generation_config: str | None = None,
        **kw,
    ) -> None:
        super().__init__(name, **kw)
        self._use_generation_config(generation_config, revision)
        from vllm import LLM  # optional: `pip install vllm` (Linux + CUDA)

        self.kind = "chat" if chat else "completion"  # type: ignore[misc]
        self.chat = chat
        llm_kw: dict[str, Any] = {
            "model": name,
            "dtype": dtype,
            "revision": revision,
            "gpu_memory_utilization": gpu_memory_utilization,
            "tensor_parallel_size": tensor_parallel_size,
            # vLLM's own reading of generation_config.json is off: the resolved settings
            # (`default_sampling`, the same as transformers') are passed explicitly instead.
            "generation_config": "vllm",
        }
        if max_model_len:
            llm_kw["max_model_len"] = max_model_len
        self.llm = LLM(**llm_kw)
        self.tokenizer = self.llm.get_tokenizer()

    def sampling_params(self, prompt: Prompt, n: int, temperature: float | None):
        """Greedy decoding (temperature 0) draws one sequence; see `generate`."""
        from vllm import SamplingParams

        stops, max_new = _limits(prompt, self.chat)
        decoding = self._decoding(temperature)
        return SamplingParams(
            n=n if decoding["temperature"] > 0 else 1,
            presence_penalty=0.0,
            frequency_penalty=0.0,
            max_tokens=max_new,
            stop=list(stops) or None,
            **decoding,
        )

    def generate(self, prompt: Prompt, n: int, temperature: float | None) -> list[str]:
        ids = encode_prompt(self.tokenizer, prompt, self.chat)
        params = self.sampling_params(prompt, n, temperature)
        outs = self.llm.generate([{"prompt_token_ids": ids}], params, use_tqdm=False)
        stops, _ = _limits(prompt, self.chat)
        texts = [cut_at_stop(o.text, stops)[0] for o in outs[0].outputs]
        return texts * n if params.n == 1 and n > 1 else texts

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
