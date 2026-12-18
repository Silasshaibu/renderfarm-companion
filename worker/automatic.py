"""Paired local Blender worker. One render at a time, with independent heartbeats."""
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

import renderfarm_worker as worker

SESSION = Path.home() / ".renderfarm" / "session.json"


def check_assets(manifest):
    assets = manifest["assets"]
    if manifest.get("layout") != "blender-tree-v1" or not manifest["scene_path"].lower().endswith(".blend"):
        raise ValueError("Expected a Blender scene")
    if manifest["scene_path"] not in {a["path"] for a in assets}:
        raise ValueError("Missing main scene")
    for asset in assets:
        url = urlparse(asset["blob_url"])
        if (url.scheme != "https" or not (url.hostname or "").endswith(".public.blob.vercel-storage.com")
                or not re.fullmatch(r"[0-9a-f]{64}", asset["sha256"])):
            raise ValueError("Invalid render asset")


def run(stop):
    blender = worker.find_blender()
    if not blender:
        raise RuntimeError("Install Blender or set BLENDER_PATH")
    version = subprocess.check_output([blender, "--version"], stdin=subprocess.DEVNULL,
                                      timeout=45, text=True)
    major, minor = re.search(r"Blender (\d+)\.(\d+)", version).groups()
    info = dict(host=worker.WORKER_HOSTNAME, software=f"blender-{major}-{minor}",
                gpu=bool(worker.detect_gpu()["available"]))
    print("Worker ready", info, flush=True)

    def report(token, action, active=None):
        return worker._api("POST", "/workers", token, dict(info, action=action, active=active))

    def heartbeat(token, number, finished):
        while not finished.is_set():
            try:
                report(token, "heartbeat", number)
            except Exception as error:
                print("Heartbeat:", type(error).__name__, flush=True)
            if finished.wait(20):
                break

    while not stop.is_set():
        try:
            token = json.loads(SESSION.read_text(encoding="utf8"))["token"] if SESSION.exists() else None
            if not token:
                stop.wait(5)
                continue
            job = report(token, "claim")["job"]
            if not job:
                stop.wait(15)
                continue
            print("Claimed", job["jobNumber"], flush=True)
            finished = threading.Event()
            thread = threading.Thread(target=heartbeat, args=(token, job["jobNumber"], finished), daemon=True)
            thread.start()
            try:
                check_assets(job["manifest"])
                worker.render_job(job, {"blender": blender}, token)
            except Exception as error:
                print("Render error", type(error).__name__, flush=True)
                current = next((j for j in worker.jobs_list(token) if str(j["id"]) == str(job["id"])), None)
                if current and current["status"] == "running" and current["workerHost"] == info["host"]:
                    worker.job_update(job["id"], token, status="failed",
                                      status_description="Worker error: " + type(error).__name__)
            finally:
                finished.set()
                thread.join()
                report(token, "heartbeat")
        except Exception as error:
            print("Worker retry:", type(error).__name__, getattr(error, "code", ""), flush=True)
            stop.wait(15)


if __name__ == "__main__":
    stop = threading.Event()
    if "--supervised" in sys.argv:
        # Companion owns the write end. Finish the current job on shutdown.
        def monitor():
            sys.stdin.buffer.read()
            stop.set()
        threading.Thread(target=monitor, daemon=True).start()
    run(stop)
