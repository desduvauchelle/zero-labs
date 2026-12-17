# ZeroLabs

A free, open-source voice generator that runs entirely on your own computer. Type text, pick a voice
(or clone one from a short sample you have the right to use), generate, play, export a WAV.
No account, no API key, nothing uploaded.

It uses the open [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) model (Apache-2.0): through
[MLX Audio](https://github.com/Blaizzy/mlx-audio) on Apple Silicon Macs, and through PyTorch on Windows and Linux.

> **Status: work in progress.** The code is being verified platform by platform. This page will carry
> the downloads, the demo and a per-platform table of what has actually been tested once the first
> release is cut. Until then, treat everything as untested.

Code: MIT. See `docs/architecture.md` for how it is put together.
