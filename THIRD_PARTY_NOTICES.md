# Third-party notices

ZeroLabs itself is released under the MIT licence (see `LICENSE`). It uses the components below. Licences are as published by each project; check the linked repositories for the authoritative text.

How each one reaches your computer:

- **Bundled**: shipped inside the download.
- **Installed on first run**: downloaded and installed by the launcher into the app's data folder.
- **Downloaded model**: fetched from Hugging Face on first run. It is not redistributed with ZeroLabs.

## Model and engines

| Component | How it is used | Licence | URL |
|---|---|---|---|
| Qwen3-TTS 0.6B Base (Alibaba Cloud / Qwen) | Downloaded model | Apache-2.0 | https://github.com/QwenLM/Qwen3-TTS |
| `mlx-community/Qwen3-TTS-12Hz-0.6B-Base-8bit` | Downloaded model (Apple Silicon) | Apache-2.0 | https://huggingface.co/mlx-community/Qwen3-TTS-12Hz-0.6B-Base-8bit |
| `Qwen/Qwen3-TTS-12Hz-0.6B-Base` | Downloaded model (Windows, Linux) | Apache-2.0 | https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base |
| MLX | Installed on first run (Apple Silicon) | MIT | https://github.com/ml-explore/mlx |
| MLX Audio | Installed on first run (Apple Silicon) | MIT | https://github.com/Blaizzy/mlx-audio |
| `qwen-tts` | Installed on first run (Windows, Linux) | Apache-2.0 | https://github.com/QwenLM/Qwen3-TTS |
| PyTorch (`torch`, `torchaudio`) | Installed on first run (Windows, Linux) | BSD-3-Clause | https://github.com/pytorch/pytorch |

The four built-in voices were generated with Qwen3-TTS 1.7B VoiceDesign (Apache-2.0) from text descriptions. They are synthetic and are released under the repository's MIT licence. See `voices/README.md`.

## Tooling

| Component | How it is used | Licence | URL |
|---|---|---|---|
| uv | Bundled in the Mac app; installed by you once on Windows and Linux | MIT OR Apache-2.0 | https://github.com/astral-sh/uv |
| python-build-standalone | Python 3.12 downloaded by uv on first run | See the project's repository | https://github.com/astral-sh/python-build-standalone |

## Python packages (installed on first run)

Exact versions are pinned in `requirements-mlx.txt`, `requirements-torch.txt` and `requirements-torch-nodeps.txt`.

| Package | Used on | Licence | URL |
|---|---|---|---|
| transformers | All | Apache-2.0 | https://github.com/huggingface/transformers |
| huggingface_hub | All | Apache-2.0 | https://github.com/huggingface/huggingface_hub |
| numpy | All | BSD-3-Clause | https://github.com/numpy/numpy |
| scipy | All | BSD-3-Clause | https://github.com/scipy/scipy |
| accelerate | Windows, Linux | Apache-2.0 | https://github.com/huggingface/accelerate |
| librosa | Windows, Linux | ISC | https://github.com/librosa/librosa |
| soundfile | Windows, Linux | BSD-3-Clause (bundles libsndfile, LGPL-2.1) | https://github.com/bastibe/python-soundfile |
| sox (Python wrapper) | Windows, Linux | BSD-3-Clause | https://github.com/rabitt/pysox |
| onnxruntime | Windows, Linux | MIT | https://github.com/microsoft/onnxruntime |
| einops | Windows, Linux | MIT | https://github.com/arogozhnikov/einops |
| psutil | Windows, Linux | BSD-3-Clause | https://github.com/giampaolo/psutil |

Other transitive dependencies: see the lock files (`requirements-mlx.lock`, `requirements-torch-linux.lock`, `requirements-torch-windows.lock`). Most are MIT, BSD or Apache-2.0. `tqdm` and `certifi` are MPL-2.0.

## Notes on the LGPL and MPL components

- `soundfile` on Windows and Linux ships a copy of libsndfile (LGPL-2.1) inside its package. ZeroLabs does not modify it. It is installed on your machine from PyPI and can be replaced with another build of libsndfile.
- MPL-2.0 components (`tqdm`, `certifi`) are used unmodified.
