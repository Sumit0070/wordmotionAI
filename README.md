# WordMotion AI

A responsive text-to-video web studio. Describe a short scene or a longer story, choose the final runtime, and WordMotion generates shorter clips through a queue-backed video model, then stitches them into one MP4.

## What it does

- Mobile-first web interface.
- Any positive final runtime can be entered. There is no app-imposed minimum output duration.
- Short provider clips are generated in batches and joined with FFmpeg for long-form output.
- A final clip that is shorter than the model's minimum generation length is trimmed to the requested runtime.
- Blank paragraphs or `---` separators in the prompt are treated as separate scene prompts.
- Estimated cost is shown before generation.
- Provider API key remains on the server in `.env`.
- Safety checker is enabled in every generation request.

## Important limits

There is no truly unlimited video generation. Model endpoints impose per-clip duration and content rules, and long projects consume more generation credits, storage, bandwidth, and processing time. This version uses **Kling 4.5 Preview through fal**. The endpoint currently documents 3–45 second clips, 480p Draft Mode and 1080p output. WordMotion gets around the per-clip duration ceiling by generating multiple clips and joining them, not by bypassing model restrictions.

The estimate uses the model page's listed rates of $0.066 per second at 480p and $0.246 per second at 1080p. These are indicative prices only and can change. Check the provider dashboard before starting a large render.

The initial version keeps active job state in memory. Keep the server running until a render completes. For public deployment, add user authentication, persistent job storage, per-user quotas, cloud object storage, webhook-based queue updates, and a reverse proxy with HTTPS.

## Run locally

You need Python 3.11+, FFmpeg, and a fal API key.

```bash
# 1. Create and activate a virtual environment
python -m venv .venv
# macOS/Linux:
source .venv/bin/activate
# Windows PowerShell:
.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure the key
cp .env.example .env
# Edit .env and set FAL_KEY=your_server_side_key

# 4. Start the app
python app.py
```

Open `http://localhost:8000` in a browser.

## Run with Docker

```bash
cp .env.example .env
# Add your FAL_KEY to .env
docker build -t wordmotion-ai .
docker run --rm -p 8000:8000 --env-file .env -v "$(pwd)/outputs:/app/outputs" -v "$(pwd)/work:/app/work" wordmotion-ai
```

Open `http://localhost:8000`.

## Scene prompt tips

Use a single paragraph for one continuous concept. For a story with multiple beats, add a blank line or `---` between scenes. The app assigns those prompts to generated clips and adds continuity directions to later clips. For stronger character consistency, repeat key character descriptions in each scene; text-only generation cannot guarantee perfect identity continuity between separate clips.

## Provider connection

The selected [Kling 4.5 Preview endpoint](https://fal.ai/models/kling/v4.5-preview/text-to-video) documents per-clip durations from 3 to 45 seconds, and fal’s [queue API docs](https://fal.ai/docs/api-reference/inference-api) describe the asynchronous submit/status/result flow used here.

The server submits requests to `https://queue.fal.run/kling/v4.5-preview/text-to-video`, polls the returned status URL, retrieves the result using the returned response URL, and downloads the MP4. The browser never receives the API key.


## Install WordMotion on Android (PWA)

WordMotion is now PWA-enabled. After it is deployed to a public HTTPS domain:

1. Open the deployed URL in Chrome on Android.
2. Wait for the page to finish loading once while online.
3. Open Chrome's three-dot menu and choose **Install app** or **Add to Home screen**.
4. Confirm. WordMotion appears in the app drawer/home screen and opens in a standalone window.

The app shell can load offline after it has been visited, but video generation, project status, and downloads require the server and an internet connection.

## Deploy with Render

This repository includes `render.yaml` for a Docker-based Render Web Service. Push this folder to a Git repository, create a new Blueprint in Render from that repository, and add `FAL_KEY` as a secret environment variable in the service settings. Do not put the key in source code, frontend files, the Android package, or chat. Use a private repository.

**Operational warning:** the current app stores job state in process memory and writes generated videos to local disk. A restart can lose active job state, and ephemeral hosting can remove output files. For dependable public use, add authentication, persistent job storage, a durable media store, usage limits, and a persistent disk before accepting real users. The free/sleeping hosting tiers are not suitable for long renders. Have a parent or guardian handle any hosting account or paid provider billing.
