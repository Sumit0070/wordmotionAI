from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "outputs"
WORK_DIR = BASE_DIR / "work"
OUTPUT_DIR.mkdir(exist_ok=True)
WORK_DIR.mkdir(exist_ok=True)
load_dotenv(BASE_DIR / ".env")

FAL_KEY = os.getenv("FAL_KEY", "").strip()
FAL_ENDPOINT = "https://queue.fal.run/kling/v4.5-preview/text-to-video"
# Current published list rates on the selected endpoint. These are estimates,
# not guaranteed quotes; provider pricing can change.
RATE_USD_PER_SECOND = {"480p": 0.066, "1080p": 0.246}

app = FastAPI(title="WordMotion AI", version="1.0.0")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
app.mount("/outputs", StaticFiles(directory=OUTPUT_DIR), name="outputs")

jobs: dict[str, dict[str, Any]] = {}


class ProjectRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=52_000)
    duration_seconds: float = Field(gt=0)
    clip_seconds: int = Field(default=10, ge=3, le=45)
    resolution: str = "1080p"
    aspect_ratio: str = "16:9"

    @field_validator("duration_seconds")
    @classmethod
    def finite_duration(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Duration must be a finite number")
        return value

    @field_validator("resolution")
    @classmethod
    def valid_resolution(cls, value: str) -> str:
        if value not in RATE_USD_PER_SECOND:
            raise ValueError("Resolution must be 480p or 1080p")
        return value

    @field_validator("aspect_ratio")
    @classmethod
    def valid_aspect_ratio(cls, value: str) -> str:
        allowed = {"16:9", "9:16", "1:1", "4:3", "3:4", "21:9", "auto"}
        if value not in allowed:
            raise ValueError("Unsupported aspect ratio")
        return value


def split_scenes(prompt: str) -> list[str]:
    """Treat blank paragraphs or --- separators as user-authored scene beats."""
    chunks = re.split(r"\n\s*\n+|\n\s*---+\s*\n", prompt.strip())
    scenes = [re.sub(r"\s+", " ", part).strip() for part in chunks if part.strip()]
    return scenes or [prompt.strip()]


def build_scene_prompt(scene: str, index: int) -> str:
    camera_beats = [
        "Use a cinematic establishing shot with deliberate camera movement.",
        "Continue the same visual world with a medium tracking shot.",
        "Continue the same action with expressive close-ups and natural movement.",
        "Use a wider environmental shot, keeping the same characters and art direction.",
        "Continue the sequence with a gentle camera orbit and clear subject focus.",
    ]
    if index == 0:
        return scene
    return (
        f"{scene}\n\nContinuity direction: this is scene {index + 1} in one larger film. "
        "Preserve the established characters, clothing, setting, color palette, and visual style. "
        f"{camera_beats[index % len(camera_beats)]} Avoid sudden character redesigns."
    )


async def fal_submit_and_wait(
    client: httpx.AsyncClient,
    prompt: str,
    duration: int,
    resolution: str,
    aspect_ratio: str,
    progress_callback,
) -> str:
    headers = {"Authorization": f"Key {FAL_KEY}", "Content-Type": "application/json"}
    payload = {
        "prompt": prompt,
        "duration": duration,
        "resolution": resolution,
        "aspect_ratio": aspect_ratio,
        "enable_safety_checker": True,
    }

    response = await client.post(FAL_ENDPOINT, headers=headers, json=payload)
    if response.is_error:
        detail = response.text[:1200]
        raise RuntimeError(f"Video provider rejected the request ({response.status_code}): {detail}")
    submitted = response.json()
    status_url = submitted.get("status_url")
    response_url = submitted.get("response_url")
    if not status_url or not response_url:
        raise RuntimeError("The video provider did not return queue status/result URLs.")

    while True:
        await asyncio.sleep(3)
        status_response = await client.get(status_url, headers=headers, timeout=60)
        if status_response.is_error:
            raise RuntimeError(f"Could not read generation status: {status_response.text[:800]}")
        status_data = status_response.json()
        status = status_data.get("status", "IN_PROGRESS")
        await progress_callback(status_data)
        if status == "COMPLETED":
            break

    result_response = await client.get(response_url, headers=headers, timeout=120)
    if result_response.is_error:
        raise RuntimeError(f"Could not retrieve generated clip: {result_response.text[:1000]}")
    result = result_response.json()
    video_url = (result.get("video") or {}).get("url")
    if not video_url:
        raise RuntimeError(f"The provider completed without a video URL: {json.dumps(result)[:1000]}")
    return video_url


async def download_video(client: httpx.AsyncClient, url: str, destination: Path) -> None:
    async with client.stream("GET", url, timeout=httpx.Timeout(300.0, connect=30.0)) as response:
        response.raise_for_status()
        with destination.open("wb") as file:
            async for chunk in response.aiter_bytes(1024 * 1024):
                file.write(chunk)


async def run_ffmpeg(args: list[str]) -> None:
    if not shutil.which("ffmpeg"):
        raise RuntimeError("FFmpeg is not installed. Install FFmpeg or run this app with Docker.")
    process = await asyncio.create_subprocess_exec(
        "ffmpeg", *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await process.communicate()
    if process.returncode != 0:
        raise RuntimeError(f"FFmpeg could not combine the clips: {stderr.decode(errors='ignore')[-1800:]}")


async def process_project(job_id: str, data: ProjectRequest) -> None:
    job = jobs[job_id]
    project_dir = WORK_DIR / job_id
    project_dir.mkdir(parents=True, exist_ok=True)
    scenes = split_scenes(data.prompt)
    clip_count = math.ceil(data.duration_seconds / data.clip_seconds)
    # A provider requires at least 3 seconds per generated clip. Very short
    # requested outputs are generated at 3 seconds and trimmed in the final file.
    clip_durations: list[int] = []
    remaining = data.duration_seconds
    for _ in range(clip_count):
        requested = min(float(data.clip_seconds), remaining)
        clip_durations.append(max(3, math.ceil(requested)))
        remaining -= requested

    downloaded_clips: list[Path] = []
    semaphore = asyncio.Semaphore(2)
    completed_count = 0
    total_count = len(clip_durations)

    async def make_one(index: int, clip_duration: int) -> tuple[int, Path]:
        nonlocal completed_count
        async with semaphore:
            scene = scenes[index % len(scenes)]
            scene_prompt = build_scene_prompt(scene, index)
            job["current_scene"] = index + 1
            job["message"] = f"Generating scene {index + 1} of {total_count}"
            job["status"] = "generating"

            async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=30.0)) as client:
                async def on_status(status_data: dict[str, Any]) -> None:
                    state = status_data.get("status", "IN_PROGRESS")
                    queue_position = status_data.get("queue_position")
                    job["message"] = (
                        f"Scene {index + 1}/{total_count}: waiting in provider queue (position {queue_position})"
                        if state == "IN_QUEUE" and queue_position is not None
                        else f"Scene {index + 1}/{total_count}: rendering"
                    )
                clip_url = await fal_submit_and_wait(
                    client, scene_prompt, clip_duration, data.resolution,
                    data.aspect_ratio, on_status
                )
                raw_path = project_dir / f"scene_{index + 1:05d}.mp4"
                await download_video(client, clip_url, raw_path)

            normalized_path = project_dir / f"normalized_{index + 1:05d}.mp4"
            await run_ffmpeg([
                "-y", "-i", str(raw_path),
                "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,fps=24,setsar=1,format=yuv420p",
                "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                str(normalized_path),
            ])
            completed_count += 1
            job["completed_scenes"] = completed_count
            job["progress"] = round((completed_count / total_count) * 90)
            return index, normalized_path

    try:
        job["status"] = "generating"
        job["message"] = f"Preparing {total_count} scenes"
        results = await asyncio.gather(*[
            make_one(index, seconds) for index, seconds in enumerate(clip_durations)
        ])
        downloaded_clips = [path for _, path in sorted(results, key=lambda item: item[0])]

        job["status"] = "assembling"
        job["message"] = "Joining scenes into one continuous video"
        job["progress"] = 93
        concat_file = project_dir / "clips.txt"
        with concat_file.open("w", encoding="utf-8") as handle:
            for clip in downloaded_clips:
                # Paths are generated by this app and contain no quote characters.
                handle.write(f"file '{clip.as_posix()}'\n")

        final_path = OUTPUT_DIR / f"{job_id}.mp4"
        await run_ffmpeg([
            "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file),
            "-t", str(data.duration_seconds),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(final_path),
        ])
        job["status"] = "completed"
        job["progress"] = 100
        job["message"] = "Your video is ready"
        job["video_url"] = f"/outputs/{job_id}.mp4"
    except Exception as exc:
        job["status"] = "failed"
        job["message"] = str(exc)
        job["error"] = str(exc)


@app.get("/", response_class=HTMLResponse)
async def home() -> str:
    return (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")


@app.get("/manifest.webmanifest")
async def web_manifest() -> FileResponse:
    return FileResponse(BASE_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/service-worker.js")
async def service_worker() -> FileResponse:
    # Service workers must be served from the site root to control the whole app.
    return FileResponse(BASE_DIR / "service-worker.js", media_type="application/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "provider_configured": bool(FAL_KEY),
        "ffmpeg_available": bool(shutil.which("ffmpeg")),
        "model": "Kling 4.5 Preview via fal",
    }


@app.post("/api/estimate")
async def estimate(data: ProjectRequest) -> dict[str, Any]:
    segments = math.ceil(data.duration_seconds / data.clip_seconds)
    provider_seconds = sum(
        max(3, math.ceil(min(data.clip_seconds, max(0, data.duration_seconds - i * data.clip_seconds))))
        for i in range(segments)
    )
    rate = RATE_USD_PER_SECOND[data.resolution]
    return {
        "scene_count": segments,
        "requested_seconds": data.duration_seconds,
        "estimated_provider_seconds": provider_seconds,
        "estimated_cost_usd": round(provider_seconds * rate, 2),
        "rate_usd_per_second": rate,
        "resolution": data.resolution,
        "note": "Estimate only. Actual provider billing and taxes can differ; check the provider dashboard before rendering.",
    }


@app.post("/api/projects")
async def create_project(data: ProjectRequest, background_tasks: BackgroundTasks) -> dict[str, Any]:
    if not FAL_KEY:
        raise HTTPException(status_code=503, detail="Add FAL_KEY to your .env file, then restart WordMotion AI.")
    if not shutil.which("ffmpeg"):
        raise HTTPException(status_code=503, detail="FFmpeg is required to stitch scenes. Use the included Docker setup.")

    job_id = uuid.uuid4().hex[:12]
    jobs[job_id] = {
        "id": job_id,
        "status": "queued",
        "progress": 0,
        "completed_scenes": 0,
        "total_scenes": math.ceil(data.duration_seconds / data.clip_seconds),
        "current_scene": 0,
        "message": "Project queued",
        "video_url": None,
        "error": None,
    }
    background_tasks.add_task(process_project, job_id, data)
    return jobs[job_id]


@app.get("/api/projects/{job_id}")
async def get_project(job_id: str) -> dict[str, Any]:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Project not found. Projects are kept in memory while the server is running.")
    return job


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")), reload=False)
