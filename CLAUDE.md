# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt   # torch/easyocr/librosa are heavy; use the venv, not conda base
.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000
.venv/bin/python -m pytest tests -q                       # offline tests (synthetic video + stub LLM, no Groq quota)
.venv/bin/python -m pytest tests/test_shots.py::test_hard_cuts_split_into_shots   # single test
python test_upload_and_analysis.py                        # end-to-end test (needs the server running)
python generate_video.py                                  # standalone Groq -> Replicate pipeline
```

- Config lives in `.env` at the repo root: `GROQ_API_KEY` (required) and `REPLICATE_API_TOKEN` (only for `generate_video.py`). `app.py` loads it with `override=True`.
- `tests/` is the pytest suite. The root-level `test_*.py`, `check_vision_libs.py` and `list_groq_models.py` are older standalone scripts for probing models and the API; run them directly with `python <file>`. There is no linter or build step.

## Architecture

Three parts; only the first two share code paths:

1. **Web app** ([app.py](app.py) + `static/` vanilla JS frontend, no bundler). It is a single FastAPI file, stateless on the server, with no database. Flow:
   - `POST /api/upload-video` saves the file to `uploads/`.
   - `POST /api/analyze-video` extracts keyframes with OpenCV. It writes full-size thumbnails to `static/keyframes/` and sends 512px base64 copies to Groq vision (`qwen/qwen3.8-27b`) **2 images per request** with a 1.2s sleep between batches, to stay under Groq's token-per-minute limit. A final "master synthesis" LLM call combines the per-batch reports into an executive summary and an AI-video prompt. The result is saved to `saved_responses/analysis_<ts>.txt`.
   - `POST /api/chat-followup` has the frontend resend the full analysis text and chat history on every call. The server puts the analysis in the system prompt, so the model sees only the text report, not the images.
2. **[shot_analysis/](shot_analysis/)** is the shot-level pipeline behind `POST /api/analyze-shots` (the original frame-batch `/api/analyze-video` endpoint is kept but the frontend no longer uses it). Flow in [pipeline.py](shot_analysis/pipeline.py): Whisper transcript and librosa tempo (`audio.py`) -> TransNetV2 shot boundaries (`shot_detection.py`, falls back to an HSV-histogram detector if torch/transnetv2 is missing) -> per shot: 3 keyframes, optical-flow camera motion (`motion.py`), palette/brightness/glints (`visual.py`), EasyOCR text (`ocr.py`) -> Groq Qwen returns a JSON description per shot (`llm.py`, schema in `prompts.py`) -> a final synthesis call writes the 5-section recreation prompt. Measured facts are passed to the LLM as ground truth. The LLM only returns creative fields (`video_prompt`, `product`, `summary`, schema in `prompts.py`, domain-neutral so it works for jewellery, clothing, etc.); `structured.py` then derives the legacy flat keys and assembles the full per-shot `structured_prompt` (adds measured duration, transitions in/out, aspect ratio/fps, palette, audio, positioned OCR text overlays, reference frames, constraints, and a `provenance` tag per field), and `model_prompts.py` renders it into Seedance/Veo/Kling/Runway phrasings with deterministic templates (no extra LLM calls). Old cached results lack these keys; the UI falls back to the flat fields. `GroqLLM` paces itself with a rolling per-minute token budget, and a daily-quota 429 raises `RateLimitExhausted`: the run then returns the measurements with `warnings` instead of retrying. The endpoint starts a background job (`service.py`: one job at a time, in-memory) and returns a `job_id`; the frontend polls `GET /api/analyze-shots/{job_id}` every 2s for live progress, finished shot cards, ETA and finally the result. Results are cached by SHA-256 of the video as `saved_responses/shots_cache_<hash16>.json` (only complete, warning-free runs; `force=true` bypasses it), and every run also writes `saved_responses/shots_<ts>.json`. Chat follow-ups receive `chat_context` (the report without the prompt) and only the last 4 history turns, to stay under Groq's ~7k input tokens/min. Tunables are env vars read in `config.py` (`FRAMES_PER_SHOT`, `FRAME_MAX_DIM`, `CUT_THRESHOLD`, `GROQ_TOKENS_PER_MINUTE`, ...).
3. **[generate_video.py](generate_video.py)** is a CLI script with a hardcoded scene prompt. It runs Groq `openai/gpt-oss-120b` to shorten the prompt, then Replicate CogVideoX-5B to generate the video, and downloads the MP4 to `output_videos/`. Nothing in the web app calls it.

## Gotchas

- Groq's request-size check prices each image at a high fixed cost regardless of resolution, so every extra schema field eats into the 3-frame budget. If a 413 appears, `describe_shot` retries with first+last frames only; keep the schema tight.
- Groq's free tier caps `qwen/qwen3.8-27b` at 200k tokens/day. Measured: ~7k tokens per shot at 768px frames (a 14-shot video used most of the quota); the 448px default should cut that roughly in half (estimate, not yet measured). Keep `FRAME_MAX_DIM` low.
- OCR text that appears in at least half the shots is reported once as `persistent_text` (logos/watermarks), not per shot.
- The frontend (`static/app.js`) renders shot cards, a palette-coloured timeline and the master prompt; all model/OCR text goes through `esc()` before `innerHTML`.
- Camera-motion labels are heuristics from affine fits and can combine moves on handheld or product-in-hand shots; the LLM is told to treat them as hints.

- The analyze endpoint is synchronous and slow. Sequential batches mean ~30 calls for 60 frames, and the blocking Groq and OpenCV calls run inside `async def` handlers.
- The batch size (2) appears in the prompt text, the loop, and the batch-size comment. The saved-report header string says "3 images/batch" and is stale.
- The model name `qwen/qwen3.8-27b` is hardcoded in two places in `app.py`.
- The prompts are tuned for jewelry and fashion commercials.
- `uploads/`, `static/keyframes/`, `saved_responses/` and `output_videos/` hold generated runtime data. `saved_responses/` currently has outputs committed to git.
