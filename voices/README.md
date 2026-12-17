# Preset voices

The four bundled voices (`juno`, `atlas`, `pixel`, `sage`) are **AI-generated synthetic voices**. No real person was
recorded, cloned or imitated. They are released under this repository's MIT licence, like the rest of the project.

## How they were made

Generated on GitHub Actions by `.github/workflows/presets.yml` running `tools/make_presets.py` (CPU only):

1. **Reference clip.** `Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign` (Apache-2.0) synthesised one clip per voice from a
   written description of the voice (`generate_voice_design`, language English) reading a short original sentence.
   Up to three takes with different random seeds were made per voice; the take whose faster-whisper (`base.en`)
   transcript best matched the sentence, with a duration of 6 to 14 seconds, was kept. The clip was then
   silence-trimmed and peak-normalised to -1 dBFS, and stored as 24 kHz mono 16-bit WAV.
2. **Preview clip.** The app's own server (PyTorch backend, `Qwen/Qwen3-TTS-12Hz-0.6B-Base`) generated `preview.wav`
   from each `reference.wav` + `reference.txt`, exactly as the app does when you pick a voice, reading
   "Hi, I'm <Name>. Type anything you like and I'll read it out loud, right here on your own computer."

Each folder holds `reference.wav`, `reference.txt` (the exact text spoken in the reference), `voice.json` and
`preview.wav`. The descriptions given to the model, the seeds, the durations and the transcript match scores are in
`presets-report.json` (next to this file).

| id | description given to the model |
|---|---|
| `juno` | A warm, clear woman in her thirties with a neutral American accent. Calm, friendly, unhurried narration with gentle energy. |
| `atlas` | A deep, relaxed man in his forties with a neutral American accent. Steady, reassuring documentary narrator, slow and grounded. |
| `pixel` | A bright, upbeat young woman in her twenties. Quick, playful and energetic, smiling as she speaks. |
| `sage` | An older man in his sixties with a soft British accent. Gentle, thoughtful storyteller, slightly gravelly, measured pace. |

To regenerate them, run the "Presets" workflow manually and replace this folder with its `presets` artifact.
