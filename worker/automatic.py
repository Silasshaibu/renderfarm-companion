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


def render_frame(job, blender, token, lost):
    import tempfile
    check_assets(job["manifest"])
    with tempfile.TemporaryDirectory(prefix="rf_frame_") as folder:
        scene = worker.prepare_scene_v7(job, folder)
        frame = int(job["frame"])
        output = Path(folder) / "output"
        output.mkdir(exist_ok=True)
        threads = min(job["threads"], os.cpu_count() or 1)
        command = [blender, "--background", "--factory-startup", "--disable-autoexec", scene,
                   "--threads", str(threads), "--render-output", str(output / "frame_####"),
                   "--render-format", "PNG"]
        if not job["allowGpu"] or job["manifest"].get("instance_type", "CPU").upper() == "CPU":
            command += ["--python-expr", "import bpy; bpy.context.scene.cycles.device='CPU'"]
        command += ["--render-frame", str(frame)]
        if lost.is_set():
            raise RuntimeError("Lease expired")
        import time
        deadline = time.monotonic() + job["minutes"] * 60
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.STDOUT) as proc:
            while proc.poll() is None:
                if lost.wait(1) or time.monotonic() >= deadline:
                    proc.kill()
                    raise TimeoutError("Render stopped")
        image = output / f"frame_{frame:04d}.png"
        if proc.returncode or not image.is_file() or lost.is_set():
            raise RuntimeError("Missing output or expired frame")
        return worker.upload_frame(str(image), job["jobNumber"], token)


def run(stop):
    import time
    blender = worker.find_blender()
    if not blender:
        raise RuntimeError("Install Blender or set BLENDER_PATH")
    version = subprocess.check_output([blender, "--version"], stdin=subprocess.DEVNULL,
                                      timeout=45, text=True)
    major, minor = re.search(r"Blender (\d+)\.(\d+)", version).groups()
    info = dict(host=os.environ.get("RF_WORKER_NAME") or worker.WORKER_HOSTNAME,
                software=f"blender-{major}-{minor}", gpu=bool(worker.detect_gpu()["available"]), protocol=2)
    print("Worker ready", info, flush=True)

    def report(token, action, **values):
        return worker._api("POST", "/workers", token, dict(info, action=action, **values))

    def heartbeat(token, lease, label, finished, lost):
        last_ok = time.monotonic()
        while not finished.wait(20):
            try:
                if not report(token, "renew", lease=lease, active=label).get("accepted"):
                    lost.set()
                    return
                last_ok = time.monotonic()
            except Exception:
                if time.monotonic() - last_ok > 70:
                    lost.set()
                    return

    registered = None
    while not stop.is_set():
        try:
            token = json.loads(SESSION.read_text(encoding="utf8"))["token"] if SESSION.exists() else None
            if not token:
                stop.wait(5)
                continue
            if registered != token:
                if report(token, "register").get("protocol") != 2:
                    raise RuntimeError("Dashboard needs frame scheduling support")
                registered = token
            job = report(token, "claim")["job"]
            if not job:
                stop.wait(15)
                continue
            lease = job["lease"]
            label = f"{job['jobNumber']} / {job['frame']}"
            print("Claimed", label, "attempt", job["attempt"], "threads", job["threads"], flush=True)
            finished, lost = threading.Event(), threading.Event()
            thread = threading.Thread(target=heartbeat, args=(token, lease, label, finished, lost), daemon=True)
            thread.start()
            try:
                url = render_frame(job, blender, token, lost)
            except Exception as error:
                print("Frame failed", label, type(error).__name__, flush=True)
                report(token, "fail", lease=lease)
            else:
                result = report(token, "finish", lease=lease, url=url)
                print("Accepted" if result.get("accepted") else "Stale", label, flush=True)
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
