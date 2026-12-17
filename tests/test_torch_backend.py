"""Unit tests of the PyTorch backend with fake `torch` / `qwen_tts` / `huggingface_hub` modules (no real model, no torch)."""
import sys
import types

import numpy as np
import pytest
from voiceapp import audio
from voiceapp.errors import ApiError


class FakeModel:
    instances = []

    def __init__(self):
        self.prompts_made = 0
        self.gen_calls = []
        FakeModel.instances.append(self)

    @classmethod
    def from_pretrained(cls, path, device_map=None, dtype=None):
        m = cls()
        m.kw = {"path": path, "device_map": device_map, "dtype": dtype}
        return m

    def get_supported_languages(self):
        return ["auto", "english"]

    def create_voice_clone_prompt(self, ref_audio, ref_text, x_vector_only_mode=False):
        assert isinstance(ref_audio, tuple) and ref_audio[1] == 24000
        self.prompts_made += 1
        return ("prompt", self.prompts_made, ref_text)

    def generate_voice_clone(self, text, language, voice_clone_prompt, max_new_tokens=None):
        self.gen_calls.append((text, language, voice_clone_prompt, max_new_tokens))
        return [np.ones(2400, dtype=np.float64) * 0.1], 24000


def install_fakes(monkeypatch, cuda=False, qwen=True, torch_ok=True):
    FakeModel.instances.clear()
    threads = []
    if torch_ok:
        t = types.ModuleType("torch")
        t.__version__ = "9.9-fake"
        t.float32, t.bfloat16 = "float32", "bfloat16"
        t.cuda = types.SimpleNamespace(is_available=lambda: cuda)
        t.version = types.SimpleNamespace(cuda="13.0" if cuda else None)
        t.backends = types.SimpleNamespace(mps=None)
        t.set_num_threads = threads.append

        class NoGrad:
            def __enter__(self): return self
            def __exit__(self, *a): return False
        t.no_grad = NoGrad
        monkeypatch.setitem(sys.modules, "torch", t)
    else:
        monkeypatch.setitem(sys.modules, "torch", None)  # import raises ImportError
    if qwen:
        q = types.ModuleType("qwen_tts")
        q.Qwen3TTSModel = FakeModel
        monkeypatch.setitem(sys.modules, "qwen_tts", q)
    else:
        monkeypatch.setitem(sys.modules, "qwen_tts", None)
    hub = types.ModuleType("huggingface_hub")
    hub.snapshot_download = lambda repo, local_files_only=False: "/fake/snapshot"
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    return threads


@pytest.fixture
def ref(tmp_path):
    p = tmp_path / "reference.wav"
    audio.write_wav(p, np.ones(24000, dtype=np.float32) * 0.1)
    return p


def make():
    from voiceapp.backends.torch_backend import TorchBackend
    return TorchBackend()


def test_device_selection(monkeypatch):
    monkeypatch.delenv("VOICEAPP_DEVICE", raising=False)
    install_fakes(monkeypatch, cuda=False)
    assert make().device == "cpu"
    install_fakes(monkeypatch, cuda=True)
    assert make().device == "cuda"
    monkeypatch.setenv("VOICEAPP_DEVICE", "cpu")
    assert make().device == "cpu"
    monkeypatch.setenv("VOICEAPP_DEVICE", "cuda:1")
    assert make().device == "cuda:1"
    monkeypatch.setenv("VOICEAPP_DEVICE", "tpu")
    with pytest.raises(ApiError) as e:
        make()
    assert e.value.code == "backend_unavailable" and "VOICEAPP_DEVICE" in e.value.message


def test_planned_device_when_torch_missing(monkeypatch):
    monkeypatch.delenv("VOICEAPP_DEVICE", raising=False)
    install_fakes(monkeypatch, torch_ok=False)
    b = make()
    assert b.device == "cpu"
    with pytest.raises(ApiError) as e:
        b.load()
    assert e.value.code == "backend_unavailable" and "torch" in e.value.message


def test_load_cpu_uses_float32_and_threads(monkeypatch):
    monkeypatch.delenv("VOICEAPP_DEVICE", raising=False)
    monkeypatch.setenv("VOICEAPP_THREADS", "3")
    threads = install_fakes(monkeypatch, cuda=False)
    b = make()
    b.load()
    kw = FakeModel.instances[-1].kw
    assert kw == {"path": "/fake/snapshot", "device_map": "cpu", "dtype": "float32"}
    assert threads == [3] and b.device == "cpu" and b._language == "auto"


def test_load_cuda_uses_bfloat16(monkeypatch):
    monkeypatch.delenv("VOICEAPP_DEVICE", raising=False)
    threads = install_fakes(monkeypatch, cuda=True)
    b = make()
    b.load()
    assert FakeModel.instances[-1].kw["device_map"] == "cuda:0" and FakeModel.instances[-1].kw["dtype"] == "bfloat16"
    assert threads == [] and b.device == "cuda"


def test_cuda_requested_but_missing_is_loud(monkeypatch):
    monkeypatch.setenv("VOICEAPP_DEVICE", "cuda")
    install_fakes(monkeypatch, cuda=False)
    b = make()
    with pytest.raises(ApiError) as e:
        b.load()
    assert "VOICEAPP_DEVICE=cpu" in e.value.message


def test_qwen_import_failure_names_package(monkeypatch):
    monkeypatch.setenv("VOICEAPP_DEVICE", "cpu")
    install_fakes(monkeypatch, qwen=False)
    with pytest.raises(ApiError) as e:
        make().load()
    assert e.value.code == "backend_unavailable" and "qwen-tts==0.1.1" in e.value.message


def test_prompt_cache_and_output(monkeypatch, ref):
    monkeypatch.setenv("VOICEAPP_DEVICE", "cpu")
    install_fakes(monkeypatch)
    b = make()
    b.load()
    m = FakeModel.instances[-1]
    out, rate = b.synthesize("Hello there.", str(ref), "hello transcript")
    b.synthesize("Second sentence.", str(ref), "hello transcript")
    assert m.prompts_made == 1 and len(m.gen_calls) == 2  # reference encoded once for many sentences
    assert out.dtype == np.float32 and out.ndim == 1 and rate == 24000
    assert m.gen_calls[0][1] == "auto" and m.gen_calls[0][3] > 0
    b.synthesize("Third.", str(ref), "different transcript")
    assert m.prompts_made == 2
    audio.write_wav(ref, np.ones(24000, dtype=np.float32) * 0.2)  # file changed -> new key
    import os
    os.utime(ref, ns=(1, 1))
    b.synthesize("Fourth.", str(ref), "hello transcript")
    assert m.prompts_made == 3


def test_oom_message(monkeypatch):
    monkeypatch.setenv("VOICEAPP_DEVICE", "cpu")
    install_fakes(monkeypatch)
    b = make()
    e = b._translate(RuntimeError("CUDA out of memory. Tried to allocate 2 GiB"), "generating speech")
    assert "VOICEAPP_DEVICE=cpu" in str(e) and "Ran out of GPU memory" in str(e)
    e = b._translate(RuntimeError("CUDA error: device-side assert"), "generating speech")
    assert "VOICEAPP_DEVICE=cpu" in str(e)
    plain = ValueError("x")
    assert b._translate(plain, "x") is plain


def test_check_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICEAPP_DEVICE", "cpu")
    from voiceapp.backends.torch_backend import _REQUIRED
    b = make()
    assert not b.check_snapshot(b.model_id, tmp_path)
    for rel in _REQUIRED:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x")
    assert b.check_snapshot(b.model_id, tmp_path)


@pytest.mark.parametrize("platform_name,machine,expected", [
    ("linux", "x86_64", "torch"), ("win32", "AMD64", "torch"), ("darwin", "x86_64", "torch"), ("darwin", "arm64", "mlx")])
def test_select_backend(monkeypatch, platform_name, machine, expected):
    import platform
    from voiceapp import backends
    monkeypatch.delenv("VOICEAPP_BACKEND", raising=False)
    monkeypatch.setenv("VOICEAPP_DEVICE", "cpu")
    monkeypatch.setattr(sys, "platform", platform_name)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    assert backends.select_backend().name == expected
