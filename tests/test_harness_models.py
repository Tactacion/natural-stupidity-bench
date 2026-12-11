"""Model adapters against fake SDK clients and fake backend modules: request shapes only.

Nothing here downloads weights, imports torch/vllm/mlx, or opens a network connection.
"""

from __future__ import annotations

import socket
import sys
import types
from types import SimpleNamespace as NS

import pytest

from nsb.eval.dummy import toy_arithmetic
from nsb.eval.prompting import ExemplarPool, build_prompt
from nsb.models.anthropic_api import AnthropicModel
from nsb.models.base import Prompt, cache_id, cut_at_stop
from nsb.models.local_hf import NEUTRAL_SAMPLING, HFModel, encode_prompt
from nsb.models.openai_api import OpenAIChatModel, OpenRouterBaseModel, OpenRouterChatModel
from nsb.models.stub import StubModel


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(k, raising=False)

    def refuse(*a, **k):
        raise RuntimeError("tests must not open network connections")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def toy_prompt(mode: str = "human") -> Prompt:
    spec = toy_arithmetic()
    pool = ExemplarPool(spec, spec.loader(["dev"]))
    return build_prompt(spec, spec.loader(["test_public"])[0], mode, pool=pool)[0]


class Recorder:
    """Fake SDK namespace: records every call's kwargs and returns `reply(**kw)`."""

    def __init__(self, reply):
        self.calls: list[dict] = []
        self.reply = reply

    def create(self, **kw):
        self.calls.append(kw)
        return self.reply(**kw)


# ---- anthropic -------------------------------------------------------------------------------


def _anthropic(reply, **kw) -> tuple[AnthropicModel, Recorder]:
    rec = Recorder(reply)
    client = NS(messages=rec)
    return AnthropicModel("claude-opus-5-5", allow_paid=True, client=client, **kw), rec


def _msg(text="56", stop="end_turn", i=10, o=3):
    return NS(
        content=[NS(type="thinking", thinking=""), NS(type="text", text=text)],
        stop_reason=stop,
        usage=NS(input_tokens=i, output_tokens=o),
    )


def test_anthropic_request_shape_and_no_temperature():
    m, rec = _anthropic(lambda **kw: _msg(), effort="low", concurrency=3)
    out = m.generate(toy_prompt(), 5, 1.0)
    assert out == ["56"] * 5
    assert len(rec.calls) == 5
    req = rec.calls[0]
    assert "temperature" not in req and "top_p" not in req and "top_k" not in req
    assert req["model"] == "claude-opus-5-5"
    assert req["output_config"] == {"effort": "low"}
    assert "real person" in req["system"]
    assert [t["role"] for t in req["messages"]] == ["user"]
    assert "fallbacks" not in req and "betas" not in req  # refusal fallbacks deliberately off
    assert m.usage == {"requests": 5, "input_tokens": 50, "output_tokens": 15}
    assert m.honours_temperature is False


def test_anthropic_refusal_is_an_invalid_sample():
    m, _ = _anthropic(lambda **kw: _msg(text="I can't", stop="refusal"), concurrency=1)
    assert m.generate(toy_prompt(), 2, 1.0) == ["", ""]


def test_anthropic_client_is_lazy():
    m = AnthropicModel("claude-opus-5-5", allow_paid=True)
    assert m._client is None  # constructing never touches credentials


# ---- openai / openrouter ---------------------------------------------------------------------


def test_openai_one_request_with_n_choices():
    rec = Recorder(
        lambda **kw: NS(
            choices=[NS(message=NS(content="56")) for _ in range(kw["n"])],
            usage=NS(prompt_tokens=7, completion_tokens=2 * kw["n"]),
        )
    )
    m = OpenAIChatModel("gpt-x", allow_paid=True, client=NS(chat=NS(completions=rec)))
    p = toy_prompt("expert")
    assert m.generate(p, 4, 1.0) == ["56"] * 4
    (req,) = rec.calls
    assert req["n"] == 4 and req["temperature"] == 1.0
    assert req["max_completion_tokens"] == p.chat_max_tokens
    assert req["messages"][0]["role"] == "system"


def test_openrouter_chat_one_request_per_sample():
    rec = Recorder(lambda **kw: NS(choices=[NS(message=NS(content="x"))], usage=None))
    m = OpenRouterChatModel(
        "meta/llama",
        allow_paid=True,
        client=NS(chat=NS(completions=rec)),
        extra_body={"provider": {"order": ["p"]}},
    )
    assert m.generate(toy_prompt(), 3, 1.0) == ["x"] * 3
    assert len(rec.calls) == 3
    assert all(c["top_p"] == 1.0 and "n" not in c for c in rec.calls)
    assert rec.calls[0]["extra_body"] == {"provider": {"order": ["p"]}}


def test_openrouter_base_gets_the_fewshot_document():
    rec = Recorder(lambda **kw: NS(choices=[NS(text=" 54\n\nQ: next")], usage=None))
    m = OpenRouterBaseModel(
        "meta/llama-base", allow_paid=True, client=NS(completions=rec), concurrency=1
    )
    p = toy_prompt()
    assert m.generate(p, 2, 1.0) == [" 54", " 54"]
    req = rec.calls[0]
    assert req["prompt"] == p.text and req["prompt"].endswith("A:")
    assert req["stop"] == ["\n"] and req["max_tokens"] == p.max_tokens
    assert m.kind == "completion"


# ---- local HF / vLLM / MLX -------------------------------------------------------------------


class FakeTokenizer:
    bos = 1

    def __init__(self):
        self.encoded: list[tuple[str, bool]] = []

    def encode(self, text, add_special_tokens=True):
        self.encoded.append((text, add_special_tokens))
        return ([self.bos] if add_special_tokens else []) + [ord(c) for c in text[:5]]

    def apply_chat_template(self, msgs, add_generation_prompt, tokenize):
        assert add_generation_prompt and not tokenize
        return "<bos>" + "".join(f"<{m['role']}>{m['content']}" for m in msgs) + "<assistant>"


def test_encode_prompt_adds_bos_once():
    tok = FakeTokenizer()
    p = toy_prompt()
    ids = encode_prompt(tok, p, chat=False)
    assert ids[0] == FakeTokenizer.bos and tok.encoded[-1] == (p.text, True)
    encode_prompt(tok, p, chat=True)
    text, special = tok.encoded[-1]
    assert text.startswith("<bos><system>") and special is False  # template already has BOS


def test_hf_generation_kwargs_are_neutral():
    m = HFModel.__new__(HFModel)  # skip __init__: no torch, no weights
    m.chat, m.pad_id, m.tokenizer = False, 0, FakeTokenizer()
    p = toy_prompt()
    kw = m.generation_kwargs(p, 20, 1.0)
    assert kw["do_sample"] is True and kw["temperature"] == 1.0
    assert kw["top_k"] == 0 and kw["top_p"] == 1.0 and kw["repetition_penalty"] == 1.0
    assert kw["num_return_sequences"] == 20 and kw["max_new_tokens"] == p.max_tokens
    assert kw["stop_strings"] == ["\n"]
    m.chat = True
    kw = m.generation_kwargs(p, 20, 1.0)
    assert "stop_strings" not in kw and kw["max_new_tokens"] == p.chat_max_tokens
    assert m.generation_kwargs(p, 1, 0.0)["do_sample"] is False


def test_vllm_ignores_checkpoint_generation_config(monkeypatch):
    seen: dict = {}

    class FakeLLM:
        def __init__(self, **kw):
            seen["llm"] = kw

        def get_tokenizer(self):
            return FakeTokenizer()

        def generate(self, prompts, sp, use_tqdm=False):
            seen["prompts"], seen["sp"] = prompts, sp
            return [NS(outputs=[NS(text=" 56\nQ: 9 × 9") for _ in range(sp.n)])]

    class FakeSamplingParams:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    monkeypatch.setitem(
        sys.modules, "vllm", types.SimpleNamespace(LLM=FakeLLM, SamplingParams=FakeSamplingParams)
    )
    from nsb.models.local_hf import VLLMModel

    m = VLLMModel("Qwen/Qwen2.5-7B", chat=False)
    assert seen["llm"]["generation_config"] == "vllm"
    out = m.generate(toy_prompt(), 3, 1.0)
    assert out == [" 56"] * 3
    sp = seen["sp"]
    for k, v in NEUTRAL_SAMPLING.items():
        assert getattr(sp, k) == v
    assert sp.n == 3 and sp.temperature == 1.0 and sp.stop == ["\n"]
    assert "prompt_token_ids" in seen["prompts"][0]  # token ids, so BOS is under our control


def test_mlx_uses_neutral_sampler(monkeypatch):
    seen: dict = {}

    def make_sampler(**kw):
        seen["sampler"] = kw
        return "sampler"

    def stream_generate(model, tok, prompt, max_tokens, sampler):
        seen["prompt"] = prompt
        for piece in [" 5", "6", "\n", "Q:"]:
            yield NS(text=piece)

    fake = types.ModuleType("mlx_lm")
    fake.load = lambda name: ("model", FakeTokenizer())
    fake.stream_generate = stream_generate
    sample_utils = types.ModuleType("mlx_lm.sample_utils")
    sample_utils.make_sampler = make_sampler
    monkeypatch.setitem(sys.modules, "mlx_lm", fake)
    monkeypatch.setitem(sys.modules, "mlx_lm.sample_utils", sample_utils)
    from nsb.models.local_mlx import MLXModel

    m = MLXModel("mlx-community/x", chat=False)
    assert m.generate(toy_prompt(), 2, 1.0) == [" 56", " 56"]
    assert seen["sampler"] == {"temp": 1.0, "top_p": 0.0, "min_p": 0.0, "top_k": 0}
    assert seen["prompt"][0] == FakeTokenizer.bos


# ---- stub, helpers ---------------------------------------------------------------------------


def test_stub_needs_context_and_validates_variant():
    with pytest.raises(ValueError):
        StubModel("genius")
    with pytest.raises(ValueError):
        StubModel().generate(Prompt(messages=(), text="x"), 2, 1.0)


def test_stub_random_is_deterministic_and_well_formed():
    p = toy_prompt()
    a = StubModel("random").generate(p, 10, 1.0)
    assert a == StubModel("random").generate(p, 10, 1.0)
    assert all(x.isdigit() for x in a)


def test_cut_at_stop_and_cache_id():
    assert cut_at_stop("abc\ndef", ("\n",)) == ("abc", True)
    assert cut_at_stop("abc", ("\n", "")) == ("abc", False)
    assert cut_at_stop("a|b\nc", ("\n", "|")) == ("a", True)
    assert cache_id("anthropic:m", {"effort": "low", "concurrency": 4}) == "anthropic:m[effort=low]"
    assert cache_id("hf-base:x", {"device": "cuda"}) == "hf-base:x"
