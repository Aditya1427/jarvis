# Eval card: Piper en_US-lessac-medium on MacBook Air (M5)

Date: 2026-09-08 · v0.2 (TTS) · Weights: models/piper/ (~63 MB, git-ignored,
fetched by scripts/fetch_piper_model.sh)

## Numbers (warm service)
| Metric | Value | How |
|---|---|---|
| Synthesis latency | 92 ms | X-TTS-Latency-Ms, direct :8100 |
| Audio produced | 2.496 s (41 chars, ~110 KB WAV) | afinfo |
| Real-time factor | 0.037 (~27x faster than real-time) | 92 / 2496 |
| End-to-end via Dell | 221 ms | curl time_total from the Dell |
| Orchestration toll | ~129 ms | policy + audit write + fresh httpx + LAN + WAV, on an i3 |

## Ear test
Sounds like: ____________   <- fill this ONE blank before committing

## Decision
- Ship lessac-medium as the v0.2 voice; 27x headroom for longer sentences.
- Voice = choice, not fact: swap via JARVIS_VOICE_TTS_MODEL_PATH + re-run this card.
- Incident: /tts bound req as query param (422) - function-local Pydantic class +
  lazy annotations. Fixed v0.2.1; regression: tests/test_voice_tts_binding.py.

## Gaps -> v0.3 backlog
- Core proxy drops X-TTS-Latency-Ms (forward backend headers).
- speak_text opens a fresh httpx client per call (pool later).
