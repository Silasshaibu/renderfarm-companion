bl_info = {
    "name":        "Renderfarm Render Submitter",
    "author":      "Renderfarm",
    "version":     (2, 2, 0),
    "blender":     (3, 0, 0),
    "location":    "Properties > Render > Renderfarm Render Submitter",
    "description": "Submit render jobs to Renderfarm directly from Blender",
    "category":    "Render",
}

import bpy
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import urllib.request
import urllib.error
import urllib.parse
import http.client
import http.server
import ssl
import hashlib
import threading
import webbrowser
import os
import re
import sys
from bpy.types import Operator, Panel, PropertyGroup
from bpy.props import StringProperty, CollectionProperty
from bpy.utils import register_class, unregister_class

# ──────────────────────────────────────────────────────────────────────────────
# Config
# ──────────────────────────────────────────────────────────────────────────────
API_BASE      = "https://renderfarm-web.vercel.app/api"
WEB_BASE      = "https://renderfarm-web.vercel.app"
CALLBACK_PORT = 8989
_TOKEN_FILE   = os.path.join(os.path.dirname(__file__), ".rf_token")

# ──────────────────────────────────────────────────────────────────────────────
# Token persistence
# ──────────────────────────────────────────────────────────────────────────────
def _save_token(token, email):
    with open(_TOKEN_FILE, "w") as f:
        json.dump({"token": token, "email": email}, f)

def _load_token():
    if not os.path.exists(_TOKEN_FILE):
        return None, None
    try:
        with open(_TOKEN_FILE) as f:
            d = json.load(f)
            return d.get("token"), d.get("email")
    except Exception:
        return None, None

def _clear_token():
    if os.path.exists(_TOKEN_FILE):
        os.remove(_TOKEN_FILE)

# ──────────────────────────────────────────────────────────────────────────────
# HTTP helpers
# ──────────────────────────────────────────────────────────────────────────────
def _get(path, token):
    req = urllib.request.Request(
        f"{API_BASE}{path}",
        headers={"Authorization": f"Bearer {token}"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())

def _post(path, payload, token=None):
    data = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        f"{API_BASE}{path}", data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())

def _patch(path, payload, token):
    data = json.dumps(payload).encode()
    headers = {
        "Content-Type":  "application/json",
        "Authorization": f"Bearer {token}",
    }
    req = urllib.request.Request(
        f"{API_BASE}{path}", data=data, headers=headers, method="PATCH")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())

# ──────────────────────────────────────────────────────────────────────────────
# Browser-auth local callback server
# ──────────────────────────────────────────────────────────────────────────────
_auth_server        = None
_auth_server_thread = None

class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    """Receives the token redirect from the Renderfarm web page."""

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)

        token = params.get("token", [None])[0]
        email = params.get("email", [None])[0]

        if parsed.path == "/callback" and token and email:
            html = b"""<!DOCTYPE html><html><head>
            <meta charset="utf-8">
            <title>Renderfarm - Connected</title>
            <style>
              body{margin:0;min-height:100vh;display:flex;align-items:center;
                   justify-content:center;background:#0d0d1a;
                   font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#fff}
              .card{background:#1a1a2e;border:1px solid #2a2a4a;border-radius:16px;
                    padding:48px;text-align:center;max-width:380px}
              .icon{font-size:56px;color:#22d3ee;display:block;margin-bottom:16px}
              h1{margin:0 0 8px;font-size:22px}
              p{color:#8888aa;margin:0;font-size:14px}
            </style></head><body>
            <div class="card">
              <span class="icon">&#9889;</span>
              <h1>Blender Connected!</h1>
              <p>You can close this tab and return to Blender.</p>
            </div></body></html>"""

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html)

            def _apply():
                _on_auth_success(token, email)
                _stop_auth_server()

            bpy.app.timers.register(_apply, first_interval=0.1)

        else:
            self.send_response(400)
            self.end_headers()

    def log_message(self, fmt, *args):
        pass  # suppress terminal spam


def _start_auth_server():
    global _auth_server, _auth_server_thread
    if _auth_server:
        return
    try:
        _auth_server = http.server.HTTPServer(("127.0.0.1", CALLBACK_PORT), _CallbackHandler)
        _auth_server_thread = threading.Thread(target=_auth_server.serve_forever, daemon=True)
        _auth_server_thread.start()
    except OSError:
        pass


def _stop_auth_server():
    global _auth_server, _auth_server_thread
    if _auth_server:
        threading.Thread(target=_auth_server.shutdown, daemon=True).start()
        _auth_server        = None
        _auth_server_thread = None


def _on_auth_success(token, email):
    """Called on the main thread after the browser callback delivers the token."""
    try:
        prefs = bpy.context.preferences.addons[__name__].preferences
        prefs.access_token = token
        prefs.user_email   = email
    except Exception:
        pass

    _save_token(token, email)

    try:
        global _machine_type_cache
        scene    = bpy.context.scene
        projects = _get("/projects", token)
        _machine_type_cache = _fetch_machine_types()
        _populate_project_menu(projects)
        _populate_machine_menu(scene.rf_instance_type)
        _populate_camera_menu(bpy.context)
        _set_resolution(bpy.context)
        scene.rf_job_title   = _get_job_title()
        scene.rf_frame_range = _get_scene_frame_range()
        if not scene.rf_output_folder:
            scene.rf_output_folder = _get_output_folder()
        _populate_frame_info()
        scene.rf_status_msg  = f"Connected as {email}"
        scene.rf_status_type = "OK"
        _refresh_ui()
        _refresh_properties()
    except Exception as e:
        try:
            bpy.context.scene.rf_status_msg  = f"Connected but sync failed: {e}"
            bpy.context.scene.rf_status_type = "ERROR"
        except Exception:
            pass

# ──────────────────────────────────────────────────────────────────────────────
# UI helpers
# ──────────────────────────────────────────────────────────────────────────────
def _refresh_ui():
    bpy.ops.wm.redraw_timer(type="DRAW_WIN_SWAP", iterations=1)

def _refresh_properties():
    for area in bpy.context.screen.areas:
        if area.type == "PROPERTIES":
            area.tag_redraw()

def _get_scene_frame_range():
    s = bpy.context.scene
    return f"{s.frame_start}-{s.frame_end}"

def _get_token():
    try:
        return bpy.context.preferences.addons[__name__].preferences.access_token or None
    except Exception:
        return None

def _get_email():
    try:
        return bpy.context.preferences.addons[__name__].preferences.user_email or ""
    except Exception:
        return ""

# ──────────────────────────────────────────────────────────────────────────────
# Software / instance data
# ──────────────────────────────────────────────────────────────────────────────
BLENDER_VERSIONS = [
    ("blender-4-2-lts", "Blender 4.2 LTS", ""),
    ("blender-4-1",     "Blender 4.1",     ""),
    ("blender-4-0",     "Blender 4.0",     ""),
    ("blender-3-6-lts", "Blender 3.6 LTS", ""),
    ("blender-3-5",     "Blender 3.5",     ""),
    ("blender-3-4",     "Blender 3.4",     ""),
    ("blender-3-3-lts", "Blender 3.3 LTS", ""),
    ("blender-5-2", "Blender 5.2 LTS", ""),
]

# Fallback machine type list — used if the API is unreachable.
# Only shows machine types that were enabled at the time this addon was built.
# The live list is fetched from /api/machine-types on login.
_FALLBACK_MACHINE_TYPES = {
    "GPU": [("t4-1", "T4 16GB · 4 vCPU · 15 GB", "")],
    "CPU": [("n1-4", "CPU · 4 vCPU · 15 GB",      "")],
}

# Cache populated on login — { "GPU": [...], "CPU": [...] }
_machine_type_cache: dict = {}

def _fetch_machine_types():
    """Fetch enabled machine types from the API. Returns a dict keyed by instance type."""
    try:
        rows = _get("/machine-types")  # no auth needed
        result: dict = {"GPU": [], "CPU": []}
        for row in rows:
            instance = row.get("instance", "GPU")
            if instance not in result:
                result[instance] = []
            result[instance].append((row["id"], row["label"], ""))
        # Fall back to hardcoded list for any category with no enabled types
        for key in ("GPU", "CPU"):
            if not result.get(key):
                result[key] = _FALLBACK_MACHINE_TYPES.get(key, [("none", "Unavailable", "")])
        return result
    except Exception:
        return _FALLBACK_MACHINE_TYPES.copy()

# ──────────────────────────────────────────────────────────────────────────────
# Populate helpers
# ──────────────────────────────────────────────────────────────────────────────
def _populate_project_menu(projects):
    items = [(str(p["id"]), p["name"], "") for p in projects if p.get("isActive", True)]
    if not items:
        items = [("none", "No Projects", "")]
    bpy.types.Scene.rf_project = bpy.props.EnumProperty(
        name="Project",
        description="Renderfarm project to run the job in.",
        items=items,
    )

def _populate_machine_menu(instance_type="GPU"):
    global _machine_type_cache
    cache = _machine_type_cache if _machine_type_cache else _FALLBACK_MACHINE_TYPES
    items = cache.get(instance_type) or cache.get("GPU") or [("none", "Unavailable", "")]
    bpy.types.Scene.rf_machine_type = bpy.props.EnumProperty(
        name="Machine Type",
        description="Select the machine for your render. Enabled types are managed in Admin → Machine Types.",
        items=items,
    )

def _update_instance_type(self, context):
    _populate_machine_menu(context.scene.rf_instance_type)
    _refresh_ui()

def _populate_camera_menu(context):
    scene = context.scene
    items = [(c.name, c.name, "") for c in scene.objects if c.type == "CAMERA"]
    if not items:
        items = [("none", "No Cameras", "")]
    def _update_cam(self, context):
        obj = context.scene.objects.get(self.rf_camera_override)
        if obj:
            context.scene.camera = obj
    bpy.types.Scene.rf_camera_override = bpy.props.EnumProperty(
        name="Camera", items=items, update=_update_cam)
    if scene.camera:
        try:
            scene.rf_camera_override = scene.camera.name
        except Exception:
            pass

def _parse_frame_spec(spec):
    """
    Parse a Conductor frame spec string into a sorted list of unique frame numbers.
    Supports:
      42            single frame
      1-100         inclusive range
      1-100x2       range with step
      1,7,10-20x3   comma-separated mixed list
    Does NOT handle fml:/auto: — those are resolved before calling this.
    Returns [] on parse error.
    """
    frames = set()
    spec = spec.replace(" ", "")
    if not spec:
        return []
    for part in spec.split(","):
        if not part:
            continue
        try:
            if "x" in part:
                range_part, step = part.rsplit("x", 1)
                step = int(step)
            else:
                range_part = part
                step = 1
            if "-" in range_part.lstrip("-"):
                # handle negative numbers: find the second '-' after optional leading '-'
                stripped = range_part.lstrip("-")
                dash_idx  = stripped.find("-")
                if range_part.startswith("-"):
                    start_s = "-" + stripped[:dash_idx]
                    end_s   = stripped[dash_idx+1:]
                else:
                    idx     = range_part.find("-")
                    start_s = range_part[:idx]
                    end_s   = range_part[idx+1:]
                start = int(start_s); end = int(end_s)
                frames.update(range(start, end + 1, max(1, step)))
            else:
                frames.add(int(range_part))
        except (ValueError, ZeroDivisionError):
            pass
    return sorted(frames)


def _resolve_scout_spec(scout_expr, all_frames):
    """
    Resolve fml:N / auto:N shorthand or fall back to _parse_frame_spec.
    Returns a sorted list of scout frame numbers.
    """
    if not scout_expr or not all_frames:
        return []
    expr = scout_expr.strip()
    try:
        if expr.lower().startswith("fml:"):
            n = max(1, int(expr.split(":")[1]))
            if n == 1:
                return [all_frames[0]]
            if n == 2:
                return [all_frames[0], all_frames[-1]]
            # First, middle positions, last
            indices = [0]
            mid_count = n - 2
            for i in range(1, mid_count + 1):
                idx = round(i * (len(all_frames) - 1) / (mid_count + 1))
                indices.append(idx)
            indices.append(len(all_frames) - 1)
            return sorted(set(all_frames[i] for i in indices))
        elif expr.lower().startswith("auto:"):
            n = max(1, int(expr.split(":")[1]))
            if n >= len(all_frames):
                return list(all_frames)
            indices = [round(i * (len(all_frames) - 1) / (n - 1)) for i in range(n)] if n > 1 else [0]
            return sorted(set(all_frames[i] for i in indices))
    except (ValueError, IndexError):
        pass
    # Fall back to explicit frame spec
    explicit = _parse_frame_spec(expr)
    return [f for f in explicit if f in set(all_frames)]


def _populate_frame_info():
    """
    Recompute and write all six Frame Info read-only fields:
      Frame Spec, Scout Spec, Frame Count, Task Count,
      Scout Frame Count, Scout Task Count
    Called whenever chunk size, frame range, scout frames, or tiles change.
    """
    scene = bpy.context.scene
    try:
        import math as _math

        # ── Resolve full frame list ───────────────────────────────────────────
        frame_range = scene.rf_frame_range if scene.rf_use_custom_range else _get_scene_frame_range()
        all_frames  = _parse_frame_spec(frame_range)
        if not all_frames:
            # Fallback simple parse (handles plain "1-5" before _parse_frame_spec)
            parts = frame_range.replace(" ", "").split("-")
            try:
                start = int(parts[0]); end = int(parts[-1]) if len(parts) > 1 else start
                all_frames = list(range(start, end + 1))
            except ValueError:
                all_frames = []

        chunk = max(1, scene.rf_chunk_size)
        count = len(all_frames)
        tasks = max(1, _math.ceil(count / chunk)) if count else 0

        # ── Tile multiplier ───────────────────────────────────────────────────
        tile_count = 1
        if scene.rf_use_tiles and scene.rf_tiles.strip():
            tp = scene.rf_tiles.replace(" ", "").split("-")
            try:
                ts = int(tp[0]); te = int(tp[-1]) if len(tp) > 1 else ts
                tile_count = max(1, te - ts + 1)
            except ValueError:
                pass
        tasks *= tile_count

        # ── Scout frames ──────────────────────────────────────────────────────
        scout_frames     = []
        scout_spec_str   = ""
        scout_frame_count = 0
        scout_task_count  = 0

        if scene.rf_use_scout_frames and scene.rf_scout_frames.strip():
            scout_frames = _resolve_scout_spec(scene.rf_scout_frames.strip(), all_frames)
            scout_spec_str = ",".join(str(f) for f in scout_frames)

            # Scout frame count: every frame rendered in any chunk containing a scout frame
            # (because remote nodes execute entire chunks)
            scout_set    = set(scout_frames)
            all_frames_s = set(all_frames)
            affected_chunks = set()
            for i, f in enumerate(all_frames):
                chunk_idx = i // chunk
                if f in scout_set:
                    affected_chunks.add(chunk_idx)

            # Count all frames in affected chunks
            rendered_in_scout = sum(
                1 for i, f in enumerate(all_frames) if i // chunk in affected_chunks
            )
            scout_frame_count = rendered_in_scout * tile_count
            scout_task_count  = len(affected_chunks) * tile_count

        # ── Write to scene properties ─────────────────────────────────────────
        scene.rf_frame_spec        = frame_range
        scene.rf_scout_spec        = scout_spec_str
        scene.rf_frame_count       = str(count)
        scene.rf_task_count        = str(tasks)
        scene.rf_scout_frame_count = str(scout_frame_count) if scout_frame_count else ""
        scene.rf_scout_task_count  = str(scout_task_count)  if scout_task_count  else ""

    except Exception:
        pass


def _on_chunk_updated(self, context):  _populate_frame_info()
def _on_range_updated(self, context):  _populate_frame_info()
def _on_tiles_updated(self, context):  _populate_frame_info()
def _on_scout_updated(self, context):  _populate_frame_info()

def _set_resolution(context):
    scene = context.scene
    render = scene.render
    try:
        if scene.rf_resolution_x   <= 0: scene.rf_resolution_x   = render.resolution_x
        if scene.rf_resolution_y   <= 0: scene.rf_resolution_y   = render.resolution_y
        if scene.rf_resolution_pct <= 0: scene.rf_resolution_pct = render.resolution_percentage
        if scene.rf_samples <= 0 and scene.render.engine == "CYCLES":
            scene.rf_samples = scene.cycles.samples
    except Exception:
        pass

def _get_output_folder():
    try:
        fp     = bpy.context.blend_data.filepath
        folder = os.path.dirname(fp) if fp else os.path.expanduser("~")
        out    = os.path.join(folder, "render")
        os.makedirs(out, exist_ok=True)
        return out
    except Exception:
        return ""

def _get_job_title():
    try:
        fp   = bpy.context.blend_data.filepath
        name = os.path.splitext(os.path.basename(fp))[0] if fp else "Untitled"
        v    = bpy.app.version
        return f"Blender {v[0]}.{v[1]}.{v[2]} Linux Render {name}"
    except Exception:
        return "Blender Linux Render"

# ──────────────────────────────────────────────────────────────────────────────
# Payload builder
# ──────────────────────────────────────────────────────────────────────────────
def _build_payload(context):
    scene       = context.scene
    frame_range = scene.rf_frame_range if scene.rf_use_custom_range else _get_scene_frame_range()
    env         = {v.variable_name: v.variable_value
                   for v in scene.rf_env_vars.variables if v.variable_name}
    return {
        "provider":            scene.rf_provider,
        "title":               scene.rf_job_title,
        "project_id":          scene.rf_project if scene.rf_project not in ("none", "", None) else "",
        "instance_type":       scene.rf_instance_type,
        "machine_type":        scene.get("rf_machine_type", ""),
        "preemptible":         scene.rf_preemptible,
        "preemptible_retries": scene.rf_preemptible_retries,
        "software":            scene.rf_blender_version,
        "render_software":     scene.rf_render_software,
        "frames":              frame_range,
        "chunk_size":          scene.rf_chunk_size,
        "use_scout_frames":    scene.rf_use_scout_frames,
        "scout_frames":        scene.rf_scout_frames,
        "use_tiles":           scene.rf_use_tiles,
        "tiles":               scene.rf_tiles if scene.rf_use_tiles else "",
        "resolution_x":        scene.rf_resolution_x,
        "resolution_y":        scene.rf_resolution_y,
        "resolution_pct":      scene.rf_resolution_pct,
        "camera":              scene.get("rf_camera_override", ""),
        "samples":             scene.rf_samples,
        "output_folder":       scene.rf_output_folder,
        "disable_audio":       scene.rf_disable_audio,
        "extra_env":           env,
        "notifications": {
            "email":     getattr(scene, "rf_notify_email", True),
            "sound":     getattr(scene, "rf_notify_sound", True),
            "notify_on": getattr(scene, "rf_notify_on",    "BOTH"),
        },
        # Full render settings snapshot — used by dashboard Re-render modal to pre-fill settings
        "render_settings": {
            "samples":             scene.rf_samples,
            "resolution_x":        scene.rf_resolution_x,
            "resolution_y":        scene.rf_resolution_y,
            "resolution_pct":      scene.rf_resolution_pct,
            "output_path":         scene.rf_output_folder,
            "engine":              scene.rf_render_software.upper(),
            "cameras":             [scene.get("rf_camera_override", "Camera")],
            "active_camera":       scene.get("rf_camera_override", "Camera"),
            "chunk_size":          scene.rf_chunk_size,
            "instance_type":       scene.rf_instance_type,
            "machine_type":        scene.get("rf_machine_type", ""),
            "preemptible":         scene.rf_preemptible,
            "preemptible_retries": scene.rf_preemptible_retries,
            "scout_frames":        scene.rf_scout_frames if scene.rf_use_scout_frames else "",
            "frame_range":         frame_range,
            "blender_version":     scene.rf_blender_version,
        },
        # blender_file intentionally omitted — the blob URL is set via manifest after upload
    }

# ──────────────────────────────────────────────────────────────────────────────
# Preferences  (no email/password — auth happens in the browser)
# ──────────────────────────────────────────────────────────────────────────────
class RFPreferences(bpy.types.AddonPreferences):
    bl_idname = __name__

    access_token: StringProperty(default="")
    user_email:   StringProperty(default="")

    def draw(self, context):
        layout = self.layout
        if self.user_email:
            row = layout.row()
            row.label(text=f"Signed in as: {self.user_email}", icon="CHECKMARK")
            row.operator("rf.disconnect", text="Disconnect", icon="PANEL_CLOSE")
        else:
            layout.label(text="Click Connect in the Render Properties panel to sign in.", icon="INFO")

# ──────────────────────────────────────────────────────────────────────────────
# Property groups
# ──────────────────────────────────────────────────────────────────────────────
class RFExtraFileAsset(PropertyGroup):
    file_path: StringProperty(name="File Path", subtype="FILE_PATH")

class RFExtraDirAsset(PropertyGroup):
    dir_path: StringProperty(name="Dir Path", subtype="DIR_PATH")

class RFEnvVar(PropertyGroup):
    variable_name:  StringProperty(name="Variable")
    variable_value: StringProperty(name="Value")

class RFEnvVarList(PropertyGroup):
    variables: CollectionProperty(type=RFEnvVar)

class RFAddonProp(PropertyGroup):
    enabled:       bpy.props.BoolProperty(name="Enabled", default=False)
    name:          StringProperty(name="Name")
    version_items: StringProperty()

    def _get_versions(self, context):
        versions = self.version_items.split(",") if self.version_items else []
        return [(v, v, "") for v in versions] or [("none", "None", "")]

    menu_option: bpy.props.EnumProperty(name="Version", items=_get_versions)

# ──────────────────────────────────────────────────────────────────────────────
# Submission state machine
# ──────────────────────────────────────────────────────────────────────────────
_sub = {
    "state": "IDLE",   # IDLE | PREFLIGHT | SUBMITTING | COMPLETE | ERROR
    # PREFLIGHT
    "deps":    [],     # list of dep dicts from _scan_deps()
    "missing": [],     # deps where exists=False
    # SUBMITTING — legacy 4-step (GCP path keeps these)
    "step": 0,
    "step_states": {1: "pending", 2: "pending", 3: "pending", 4: "pending"},
    "step_progress": 0.0,
    "file_idx": 0,
    "file_total": 0,
    "file_name": "",
    "file_progress": 0.0,
    "log": [],          # last 5 lines
    # SUBMITTING — Conductor 3-bar progress (renderfarm path)
    "sub_status":         "idle",  # "analyzing"|"md5"|"uploading"|"submitting"|"done"|"error"
    "md5_total":          0,
    "md5_done":           0,
    "upload_total":       0,
    "upload_done":        0,
    "upload_bytes_total": 0,
    "upload_bytes_sent":  0,
    "job_progress":       0.0,   # 0.0 – 1.0  (bar 1, purple)
    "files":              [],    # list of per-file state dicts — drives the file rows
    # COMPLETE
    "job_number": "",
    "job_id":     "",
    "uploaded":   0,
    "skipped":    0,
    # ERROR
    "error":       "",
    "failed_step": 0,
    # control
    "cancel": False,
}

_sub_lock = threading.Lock()


def _log(msg):
    """Append a message to the in-dialog log (max 5 lines)."""
    with _sub_lock:
        _sub["log"].append(msg)
        if len(_sub["log"]) > 5:
            _sub["log"].pop(0)


def _redraw():
    """Force Blender to repaint all regions — called from a timer on the main thread."""
    try:
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                area.tag_redraw()
    except Exception:
        pass


# ──────────────────────────────────────────────────────────────────────────────
# Dependency scanner  (fast — reads bpy.data, no file I/O)
# ──────────────────────────────────────────────────────────────────────────────
def _expand_numbered_sequence(abs_first):
    """
    Given one frame of a numbered sequence, return all sibling frames on disk
    that share the same prefix/suffix with a numeric run, e.g.
      smoke_0001.vdb -> [smoke_0001.vdb, smoke_0002.vdb, ...]
    Falls back to [abs_first] when no pattern is detected.
    """
    d    = os.path.dirname(abs_first)
    name = os.path.basename(abs_first)
    if not os.path.isdir(d):
        return [abs_first]
    m = re.search(r'\d+', name[::-1])   # last run of digits
    if not m:
        return [abs_first]
    # Build a regex: <prefix><digits><suffix>
    last = list(re.finditer(r'\d+', name))[-1]
    prefix = re.escape(name[:last.start()])
    suffix = re.escape(name[last.end():])
    rx = re.compile(rf'^{prefix}\d+{suffix}$')
    out = [os.path.join(d, f) for f in os.listdir(d) if rx.match(f)]
    return sorted(out) or [abs_first]


def _scan_deps():
    """
    Inspect Blender datablocks and supported simulation caches on the main thread.
    Returns a list of dep dicts:
      { type, name, abs_path, rel_path, exists, size, referenced_by, sha256 }
    Missing references block submission. The main .blend has type="blend".
    """
    deps = []
    seen = set()   # abs_path dedup

    library = None

    def _add(dep_type, name, filepath, referenced_by="", *, abs_override=None):
        if not filepath and not abs_override:
            return
        abs_path = abs_override or bpy.path.abspath(filepath, library=library)
        abs_path = os.path.normpath(abs_path)
        if abs_path in seen:
            return
        seen.add(abs_path)
        exists = os.path.isfile(abs_path)
        size   = os.path.getsize(abs_path) if exists else 0
        deps.append({
            "type":          dep_type,
            "name":          name,
            "abs_path":      abs_path,
            "rel_path":      filepath or abs_path,
            "exists":        exists,
            "size":          size,
            "referenced_by": referenced_by,
            "sha256":        None,   # filled in during SUBMITTING/Step 2
        })

    def _add_sequence(dep_type, name, filepath, referenced_by=""):
        first = os.path.normpath(bpy.path.abspath(filepath, library=library))
        for f in _expand_numbered_sequence(first):
            _add(dep_type, os.path.basename(f), filepath, referenced_by, abs_override=f)

    # ── Images (textures, HDRIs, sequences, UDIM tiles) ──────────────────────
    for img in bpy.data.images:
        library = img.library
        if img.packed_file:
            continue                       # packed inside the .blend
        if img.source in ('GENERATED', 'VIEWER'):
            continue
        if not img.filepath:
            continue
        if img.source == 'SEQUENCE':
            _add_sequence("image", img.name, img.filepath, f'Image "{img.name}"')
        elif img.source == 'TILED':        # UDIM
            base = bpy.path.abspath(img.filepath, library=library)
            added_tile = False
            for tile in getattr(img, "tiles", []):
                tile_path = base.replace('<UDIM>', str(tile.number)).replace('1001', str(tile.number))
                _add("udim", img.name, img.filepath, f'Image "{img.name}"',
                     abs_override=os.path.normpath(tile_path))
                added_tile = True
            if not added_tile:
                _add("image", img.name, img.filepath, f'Image "{img.name}"')
        else:
            _add("image", img.name, img.filepath, f'Image "{img.name}"')

    # ── Linked libraries (.blend) ────────────────────────────────────────────
    for lib in bpy.data.libraries:
        library = getattr(lib, "parent", None)
        if lib.filepath:
            _add("library", lib.name, lib.filepath, "Linked library")

    # ── Fonts ────────────────────────────────────────────────────────────────
    for font in bpy.data.fonts:
        library = font.library
        if font.filepath in ("", "<builtin>") or getattr(font, "packed_file", None):
            continue
        _add("font", font.name, font.filepath, f'Font "{font.name}"')

    # ── Sounds ───────────────────────────────────────────────────────────────
    for snd in bpy.data.sounds:
        library = snd.library
        if getattr(snd, "packed_file", None):
            continue
        if snd.filepath:
            _add("sound", snd.name, snd.filepath, f'Sound "{snd.name}"')

    # ── Cache files (Alembic / USD CacheFile datablocks) ─────────────────────
    for cf in bpy.data.cache_files:
        library = cf.library
        if cf.filepath:
            _add("cache", cf.name, cf.filepath, "Cache file")

    # ── OpenVDB volumes (single + sequences) ─────────────────────────────────
    for vol in getattr(bpy.data, "volumes", []):
        library = vol.library
        if not vol.filepath:
            continue
        if getattr(vol, "is_sequence", False):
            _add_sequence("vdb", vol.name, vol.filepath, f'Volume "{vol.name}"')
        else:
            _add("vdb", vol.name, vol.filepath, f'Volume "{vol.name}"')

    # ── Movie clips ──────────────────────────────────────────────────────────
    for clip in bpy.data.movieclips:
        library = clip.library
        if not clip.filepath:
            continue
        if clip.source == 'SEQUENCE':
            _add_sequence("image", clip.name, clip.filepath, f'Movie clip "{clip.name}"')
        else:
            _add("movie", clip.name, clip.filepath, f'Movie clip "{clip.name}"')

    # ── External text/script datablocks ──────────────────────────────────────
    for txt in bpy.data.texts:
        library = txt.library
        if getattr(txt, "filepath", ""):
            _add("script", txt.name, txt.filepath, f'Text "{txt.name}"')

    # ── Modifier mesh caches (.mdd/.pc2) — not datablocks ────────────────────
    for obj in bpy.data.objects:
        library = obj.library
        for mod in getattr(obj, "modifiers", []):
            if mod.type == 'MESH_CACHE' and getattr(mod, "filepath", ""):
                _add("mesh_cache", f"{obj.name} cache", mod.filepath,
                     f'Object "{obj.name}" Mesh Cache')

    # ── VSE strips (sound/movie/image) ───────────────────────────────────────
    for scn in bpy.data.scenes:
        library = scn.library
        se = getattr(scn, "sequence_editor", None)
        if not se:
            continue
        for strip in getattr(se, "strips_all", getattr(se, "sequences_all", [])):
            stype = getattr(strip, "type", "")
            if stype == 'SOUND' and getattr(strip, "filepath", ""):
                _add("sound", strip.name, strip.filepath, f'VSE strip "{strip.name}"')
            elif stype == 'MOVIE' and getattr(strip, "filepath", ""):
                _add("movie", strip.name, strip.filepath, f'VSE strip "{strip.name}"')
            elif stype == 'IMAGE' and getattr(strip, "directory", ""):
                for elem in getattr(strip, "elements", []):
                    p = os.path.join(bpy.path.abspath(strip.directory, library=library), elem.filename)
                    _add("image", elem.filename, None, f'VSE strip "{strip.name}"',
                         abs_override=os.path.normpath(p))

    # Cache paths are relative to the .blend that owns the simulation.
    def _cache_dir(folder, owner, extensions):
        if not folder or not os.path.isdir(folder):
            return
        for base, dirs, files in os.walk(folder):
            dirs[:] = sorted(d for d in dirs if not d.startswith('.') and
                             not os.path.islink(os.path.join(base, d)))
            for filename in sorted(files):
                path = os.path.join(base, filename)
                if filename.lower().endswith(extensions) and not os.path.islink(path):
                    _add("simulation", filename, path, owner, abs_override=path)

    def _point_cache(owner, pc):
        if not pc or not (pc.use_disk_cache or pc.use_external):
            return
        lib = owner.library
        source = bpy.path.abspath(lib.filepath) if lib else bpy.data.filepath
        if not source:
            return
        stem = os.path.splitext(os.path.basename(source))[0]
        folder = (bpy.path.abspath(pc.filepath, library=lib) if pc.use_external and pc.filepath
                  else os.path.join(os.path.dirname(source), "blendcache_" + stem))
        prefix = pc.name or owner.name.encode("utf8").hex().upper()
        pattern = re.compile(re.escape(prefix) + r"_(-?\d+)_(\d+)\.bphys$", re.I)
        found = set()
        for filename in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            match = pattern.fullmatch(filename)
            if not match or (pc.index >= 0 and int(match[2]) != pc.index):
                continue
            path = os.path.join(folder, filename)
            found.add(int(match[1]))
            _add("simulation", filename, path, owner.name + " point cache", abs_override=path)
        if pc.is_baked or found:
            # Surface missing interior frames without enumerating arbitrary scene ranges.
            start = pc.frame_start if pc.is_baked else min(found)
            stop = pc.frame_end if pc.is_baked else max(found)
            for frame in range(start, stop + 1, max(1, pc.frame_step)):
                if frame not in found:
                    filename = f"{prefix}_{frame:06d}_{max(pc.index, 0):02d}.bphys"
                    path = os.path.join(folder, filename)
                    _add("simulation", filename, path, owner.name + " incomplete bake", abs_override=path)
                    break

    for obj in bpy.data.objects:
        for mod in obj.modifiers:
            _point_cache(obj, getattr(mod, "point_cache", None))
            if mod.type == 'FLUID' and mod.domain_settings:
                raw = mod.domain_settings.cache_directory
                if raw:
                    _cache_dir(bpy.path.abspath(raw, library=obj.library), obj.name + " fluid",
                               (".vdb", ".uni", ".bobj.gz", ".bvel.gz", ".obj", ".raw", ".uni.gz"))
            if mod.type == 'NODES':
                for bake in [mod, *getattr(mod, 'bakes', [])]:
                    raw = getattr(bake, 'bake_directory', '') or getattr(bake, 'directory', '')
                    if raw and raw != "//":
                        folder = bpy.path.abspath(raw, library=obj.library)
                        if os.path.isdir(folder):
                            for base, dirs, files in os.walk(folder):
                                if os.path.basename(base) in ("meta", "blobs"):
                                    _cache_dir(base, obj.name + " geometry nodes", (".json", ".bdata", ".bin"))
                                    dirs.clear()
        for ps in getattr(obj, "particle_systems", []):
            _point_cache(obj, ps.point_cache)
    for scn in bpy.data.scenes:
        if scn.rigidbody_world:
            _point_cache(scn, scn.rigidbody_world.point_cache)


    library = None
    for extra in getattr(bpy.context.scene, "rf_extra_files", []):
        if extra.file_path:
            _add("extra", os.path.basename(extra.file_path), extra.file_path, "Extra file")

    # ── The .blend itself ────────────────────────────────────────────────────
    blend_path = bpy.context.blend_data.filepath
    if blend_path:
        abs_blend = os.path.normpath(os.path.abspath(blend_path))
        if abs_blend not in seen:
            seen.add(abs_blend)
            exists = os.path.isfile(abs_blend)
            deps.append({
                "type":          "blend",
                "name":          os.path.basename(abs_blend),
                "abs_path":      abs_blend,
                "rel_path":      blend_path,
                "exists":        exists,
                "size":          os.path.getsize(abs_blend) if exists else 0,
                "referenced_by": "Main scene file",
                "sha256":        None,
            })

    # Recreate the same directory layout before Blender opens the scene.
    # The original scene stem is part of the disk cache lookup.
    if blend_path:
        root = os.path.dirname(abs_blend)
        for dep in deps:
            try:
                root = os.path.commonpath([root, dep["abs_path"]])
            except ValueError:
                continue
        for dep in deps:
            try:
                rel = os.path.relpath(dep["abs_path"], root)
            except ValueError:
                rel = os.path.join("_other_drives", dep["abs_path"].replace(":", "").lstrip("/\\"))
            dep["rel_path"] = rel.replace("\\", "/")
    return deps


# ──────────────────────────────────────────────────────────────────────────────
# SHA-256 helper
# ──────────────────────────────────────────────────────────────────────────────
def _sha256_file(path):
    """Return hex SHA-256 digest of a file, reading in 64 KB chunks."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# ──────────────────────────────────────────────────────────────────────────────
# Asset uploader
# ──────────────────────────────────────────────────────────────────────────────
def _upload_asset(abs_path, sha256, token, filename=None, progress_cb=None):
    """
    Upload a single asset file to Vercel Blob via the /api/assets endpoint.
    Returns the blob URL for this asset.

    1. POST /assets?action=token  — check if already uploaded; get upload URL
    2. If exists → return cached URL immediately (deduplicated)
    3. Otherwise → stream PUT directly to Vercel Blob in 64 KB chunks
    4. POST /assets?action=confirm — record the asset in the DB
    """
    fname = filename or os.path.basename(abs_path)
    size  = os.path.getsize(abs_path)

    # Step 1: request a client token (or confirm dedup)
    resp = _post(f"/assets?action=token",
                 {"sha256": sha256, "filename": fname, "size_bytes": size},
                 token)

    if resp.get("exists"):
        # Already on the server — skip upload
        return resp["url"]

    # Step 3: chunked PUT directly to Vercel Blob
    client_token = resp["clientToken"]
    upload_url   = resp["uploadUrl"]

    with open(abs_path, "rb") as fh:
        file_data = fh.read()
    total = len(file_data)

    parsed  = urllib.parse.urlparse(upload_url)
    ssl_ctx = ssl.create_default_context()
    conn    = http.client.HTTPSConnection(parsed.netloc, timeout=600, context=ssl_ctx)
    try:
        path_qs = parsed.path + (("?" + parsed.query) if parsed.query else "")
        conn.putrequest("PUT", path_qs)
        conn.putheader("Authorization",  f"Bearer {client_token}")
        conn.putheader("Content-Type",   "application/octet-stream")
        conn.putheader("Content-Length", str(total))
        conn.putheader("x-api-version",  "7")
        conn.endheaders()

        sent = 0
        while sent < total:
            chunk = file_data[sent:sent + 65536]
            conn.send(chunk)
            sent += len(chunk)
            if progress_cb and total:
                progress_cb(sent / total)

        resp_obj   = conn.getresponse()
        result     = json.loads(resp_obj.read())
        blob_url   = result.get("url", upload_url)
    finally:
        conn.close()

    # Step 4: confirm in DB
    _post("/assets?action=confirm",
          {"sha256": sha256, "url": blob_url, "filename": fname, "size_bytes": size},
          token)

    return blob_url


# ──────────────────────────────────────────────────────────────────────────────
# GCS direct uploader (used by GCP submission path)
# ──────────────────────────────────────────────────────────────────────────────
def _upload_blend_to_gcs(blend_path, token, progress_cb=None):
    """
    Upload the .blend file directly to GCS via a signed PUT URL.

    1. POST /gcp/upload-url  — API returns { uploadUrl, gcsPath }
    2. Stream PUT to GCS     — no temp buffer; reads in 64 KB chunks
    Returns gcs_path (the GCS object path within the bucket).
    """
    import time, random, string
    filename  = os.path.basename(blend_path)
    file_size = os.path.getsize(blend_path)
    temp_id   = f"{int(time.time()):x}" + "".join(
        random.choices(string.ascii_lowercase + string.digits, k=6)
    )

    resp       = _post("/gcp/upload-url", {"jobId": temp_id, "filename": filename}, token)
    upload_url = resp["uploadUrl"]
    gcs_path   = resp["gcsPath"]

    parsed  = urllib.parse.urlparse(upload_url)
    ssl_ctx = ssl.create_default_context()
    conn    = http.client.HTTPSConnection(parsed.netloc, timeout=600, context=ssl_ctx)
    try:
        path_qs = parsed.path + (("?" + parsed.query) if parsed.query else "")
        conn.putrequest("PUT", path_qs)
        conn.putheader("Content-Type",   "application/octet-stream")
        conn.putheader("Content-Length", str(file_size))
        conn.endheaders()

        sent = 0
        with open(blend_path, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                conn.send(chunk)
                sent += len(chunk)
                if progress_cb and file_size:
                    progress_cb(sent / file_size)

        resp_obj = conn.getresponse()
        resp_obj.read()   # drain body
        if not (200 <= resp_obj.status < 300):
            raise RuntimeError(f"GCS upload failed: HTTP {resp_obj.status}")
    finally:
        conn.close()

    return gcs_path


# ──────────────────────────────────────────────────────────────────────────────
# Background submission thread
# ──────────────────────────────────────────────────────────────────────────────
def _run_submission(scene_props, token, blend_path, payload):
    """
    Background daemon thread — Conductor-style pipeline:
      1. Parallel MD5 computation (ThreadPoolExecutor, max 8 workers)
      2. Server preflight check (deduplication)
      3. Create job record
      4. Parallel file upload (ThreadPoolExecutor, max 2 workers)
      5. Patch job to 'pending'

    All UI state written only to _sub dict; redraws triggered via
    bpy.app.timers.register(_redraw, ...) which runs on Blender's main thread.
    """
    def _bump_progress(val):
        with _sub_lock:
            _sub["job_progress"] = max(_sub["job_progress"], val)
        bpy.app.timers.register(_redraw, first_interval=0.05)

    try:
        # ── Step 1: Gather uploadable assets (already scanned in PREFLIGHT) ──
        with _sub_lock:
            _sub["sub_status"] = "analyzing"
            _sub["job_progress"] = 0.02
        _log("Analyzing scene dependencies…")
        bpy.app.timers.register(_redraw, first_interval=0.05)

        deps       = _sub["deps"]
        uploadable = [d for d in deps if d["exists"]]

        # Surface missing (referenced-but-not-found) files as warnings
        missing = [d for d in deps if not d["exists"]]
        if missing:
            _log(f"⚠ {len(missing)} referenced file(s) not found on disk — they will NOT be uploaded:")
            for d in missing[:20]:
                ref = d.get("referenced_by") or d["type"]
                _log(f"    ✗ {d['rel_path']}  ({ref})")
            if len(missing) > 20:
                _log(f"    …and {len(missing) - 20} more")

        # Build per-file state list that drives the UI rows
        files_state = []
        for dep in uploadable:
            fs = {
                "dep":          dep,
                "path":         dep["abs_path"],
                "name":         dep["name"],
                "size":         dep["size"],
                "hash":         None,      # SHA-256 hex digest
                "md5_done":     False,     # UI: MD5/hash phase complete
                "upload_done":  False,     # UI: upload complete
                "upload_bytes": 0,         # bytes sent so far
                "skipped":      False,     # dedup hit — already on server
            }
            files_state.append(fs)

        with _sub_lock:
            _sub["files"]     = files_state
            _sub["md5_total"] = len(files_state)
            _sub["md5_done"]  = 0
            _sub["sub_status"] = "md5"
        _bump_progress(0.05)
        _log(f"Found {len(uploadable)} assets — computing checksums in parallel…")

        # ── Step 2: Parallel hash (SHA-256 displayed as "MD5" to match Conductor) ──
        hash_lock = threading.Lock()

        def _hash_file(fs):
            if _sub.get("cancel"):
                raise InterruptedError("Cancelled")
            sha = _sha256_file(fs["path"])
            fs["dep"]["sha256"] = sha
            fs["hash"]    = sha
            fs["md5_done"] = True
            with hash_lock:
                with _sub_lock:
                    _sub["md5_done"] += 1
                    done = _sub["md5_done"]
                    total = _sub["md5_total"]
                # Update job_progress: hash phase covers 5%→30%
                _bump_progress(0.05 + 0.25 * (done / max(1, total)))
            bpy.app.timers.register(_redraw, first_interval=0.05)

        with ThreadPoolExecutor(max_workers=min(8, max(1, len(files_state)))) as pool:
            futs = {pool.submit(_hash_file, fs): fs for fs in files_state}
            for fut in as_completed(futs):
                if _sub.get("cancel"):
                    raise InterruptedError("Cancelled")
                fut.result()   # re-raise any exceptions from the thread

        _log("Checksums done — running server preflight check…")
        _bump_progress(0.30)

        # ── Step 2b: Server preflight (deduplication) ────────────────────────
        with _sub_lock:
            _sub["sub_status"] = "submitting"

        preflight_resp = _post(
            "/jobs/preflight",
            {"assets": [{"sha256": fs["hash"]} for fs in files_state]},
            token,
        )
        missing_set = set(preflight_resp.get("missing", []))

        # Mark files that are already on the server
        for fs in files_state:
            if fs["hash"] not in missing_set:
                fs["skipped"]     = True
                fs["upload_done"] = True

        to_upload = [fs for fs in files_state if not fs["skipped"]]
        skipped   = len(files_state) - len(to_upload)

        _log(f"Server needs {len(to_upload)} of {len(uploadable)} assets to upload")
        _bump_progress(0.35)

        # Build manifest
        v           = bpy.app.version
        frame_range = scene_props.get("frames", "1-1")
        parts       = frame_range.replace(" ", "").split("-")
        manifest = {
            "layout": "blender-tree-v1",
            "scene_path": next(d["rel_path"] for d in deps if d["type"] == "blend"),
            "scene":           os.path.basename(blend_path),
            "blender_version": f"{v[0]}.{v[1]}.{v[2]}",
            "renderer":        scene_props.get("render_software", "Cycles"),
            "instance_type":   scene_props.get("instance_type", "CPU"),
            "machine_type":    scene_props.get("machine_type", ""),
            "frame_start":     int(parts[0]),
            "frame_end":       int(parts[-1]) if len(parts) > 1 else int(parts[0]),
            "chunk_size":      scene_props.get("chunk_size", 1),
            "assets": [
                {
                    "path":       fs["dep"]["rel_path"],
                    "sha256":     fs["hash"],
                    "size_bytes": fs["size"],
                    "type":       fs["dep"]["type"],
                }
                for fs in files_state
            ],
        }

        # ── Step 3: Create job record ─────────────────────────────────────────
        _log("Creating job record…")
        _bump_progress(0.40)

        submit_payload = dict(payload)
        submit_payload["status"]       = "uploading"
        submit_payload["manifest"]     = manifest
        submit_payload["assets_total"] = len(uploadable)

        result     = _post("/jobs", submit_payload, token)
        job_number = result.get("jobNumber", "?")
        job_id     = result.get("id", "")

        with _sub_lock:
            _sub["job_number"] = str(job_number)
            _sub["job_id"]     = str(job_id)
            # If server held the job due to insufficient credits, flag it
            if result.get("held"):
                _sub["credit_hold"]   = True
                _sub["credit_msg"]    = result.get("message", "No credits remaining.")
                _sub["credit_balance"] = result.get("balance", 0)
        _log(f"Job {job_number} created — uploading {len(to_upload)} files…")
        _bump_progress(0.45)

        # ── Step 4: Parallel upload ────────────────────────────────────────────
        total_bytes = sum(fs["size"] for fs in to_upload)
        with _sub_lock:
            _sub["upload_total"]       = len(to_upload)
            _sub["upload_done"]        = 0
            _sub["upload_bytes_total"] = total_bytes
            _sub["upload_bytes_sent"]  = 0
            _sub["sub_status"]         = "uploading"

        sha256_to_url = {}
        upload_lock   = threading.Lock()
        uploaded      = 0

        def _upload_file(fs):
            nonlocal uploaded
            if _sub.get("cancel"):
                raise InterruptedError("Cancelled")

            def _prog(frac, _fs=fs):
                _fs["upload_bytes"] = int(frac * _fs["size"])
                with _sub_lock:
                    _sub["upload_bytes_sent"] = sum(
                        f["upload_bytes"] for f in files_state
                    )
                    total = max(1, _sub["upload_bytes_total"])
                    # Bar 3 covers 45%→95% of job_progress
                    _sub["job_progress"] = 0.45 + 0.50 * (
                        _sub["upload_bytes_sent"] / total
                    )
                bpy.app.timers.register(_redraw, first_interval=0.05)

            url = _upload_asset(
                fs["path"], fs["hash"], token,
                filename=fs["name"], progress_cb=_prog,
            )

            fs["upload_done"]  = True
            fs["upload_bytes"] = fs["size"]

            with upload_lock:
                nonlocal uploaded
                uploaded += 1
                sha256_to_url[fs["hash"]] = url or ""
                with _sub_lock:
                    _sub["upload_done"]        = uploaded
                    _sub["upload_bytes_sent"]  = sum(
                        f["upload_bytes"] for f in files_state
                    )

            bpy.app.timers.register(_redraw, first_interval=0.05)

        # Fetch cached URLs for already-deduplicated files (for the manifest)
        for fs in files_state:
            if fs["skipped"]:
                try:
                    r = _post("/assets?action=token",
                              {"sha256": fs["hash"], "filename": fs["name"],
                               "size_bytes": fs["size"]}, token)
                    if r.get("exists") and r.get("url"):
                        sha256_to_url[fs["hash"]] = r["url"]
                    else:
                        # Server cannot provide URL — re-queue for upload
                        fs["skipped"]     = False
                        fs["upload_done"] = False
                        to_upload.append(fs)
                except Exception as ex:
                    print(f"[RF] Dedup URL fetch failed for {fs['name']}: {ex}")
                    fs["skipped"]     = False
                    fs["upload_done"] = False
                    to_upload.append(fs)

        MAX_CONCURRENT_UPLOADS = 2
        with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_UPLOADS) as pool:
            futs = {pool.submit(_upload_file, fs): fs for fs in to_upload}
            for fut in as_completed(futs):
                if _sub.get("cancel"):
                    raise InterruptedError("Cancelled")
                fut.result()

        skipped = len(uploadable) - len(to_upload)   # recalculate after potential re-queue

        # ── Step 5: Finalise job ──────────────────────────────────────────────
        _log("Finalising job…")
        _bump_progress(0.96)

        resolved_assets = []
        for a in manifest["assets"]:
            entry = dict(a)
            entry["blob_url"] = sha256_to_url.get(a["sha256"], "")
            resolved_assets.append(entry)
        resolved_manifest = dict(manifest)
        resolved_manifest["assets"] = resolved_assets

        # If credit hold, keep job in holding — don't push it to pending
        final_status = "holding" if _sub.get("credit_hold") else "pending"
        _patch(
            f"/jobs?id={job_id}",
            {
                "status":          final_status,
                "assets_uploaded": uploaded + skipped,
                "manifest":        resolved_manifest,
            },
            token,
        )

        if _sub.get("credit_hold"):
            _log("Files uploaded — job is ON HOLD (no credits).")
        else:
            _log(f"Done — {uploaded} uploaded, {skipped} already cached")

        with _sub_lock:
            _sub["state"]      = "COMPLETE"
            _sub["uploaded"]   = uploaded
            _sub["skipped"]    = skipped
            _sub["job_progress"] = 1.0
            _sub["sub_status"] = "done"

        bpy.app.timers.register(_redraw, first_interval=0.05)

        # Start job poller for sound/popup notification
        _maybe_start_poller(scene_props, str(_sub.get("job_number", "")), token)

    except InterruptedError:
        with _sub_lock:
            _sub["state"]       = "ERROR"
            _sub["error"]       = "Cancelled"
            _sub["failed_step"] = _sub["step"]
        bpy.app.timers.register(_redraw, first_interval=0.05)

    except Exception as e:
        import traceback
        with _sub_lock:
            _sub["state"]       = "ERROR"
            _sub["error"]       = str(e)
            _sub["failed_step"] = _sub["step"]
        print(f"[RF] Submission error:\n{traceback.format_exc()}")
        bpy.app.timers.register(_redraw, first_interval=0.05)


# ──────────────────────────────────────────────────────────────────────────────
# GCP submission pipeline (background thread)
# ──────────────────────────────────────────────────────────────────────────────
def _run_gcp_submission(scene_props, token, blend_path, payload):
    """
    GCP-only pipeline — runs in a background daemon thread.

    Step 1: Upload .blend directly to GCS (with live progress)
    Step 2: POST /api/jobs → API auto-dispatches render VMs
    Steps 3 + 4: instantly marked done (N/A for GCP)
    """

    def _set_step(n):
        with _sub_lock:
            _sub["step"] = n
            for k in _sub["step_states"]:
                if k < n:
                    _sub["step_states"][k] = "done"
                elif k == n:
                    _sub["step_states"][k] = "active"
                else:
                    _sub["step_states"][k] = "pending"

    try:
        filename = os.path.basename(blend_path)
        deps = _sub.get("deps", [])
        # Dependency assets = everything that exists EXCEPT the .blend (→ GCS)
        uploadable = [d for d in deps if d["exists"] and d["type"] != "blend"]

        # Surface missing (referenced-but-not-found) files
        missing = [d for d in deps if not d["exists"]]
        if missing:
            _log(f"⚠ {len(missing)} referenced file(s) not found — they will NOT be uploaded:")
            for d in missing[:20]:
                _log(f"    ✗ {d['rel_path']}")

        # Per-file state drives the redesigned Progress tab rows
        files_state = [{
            "dep": dep, "path": dep["abs_path"], "name": dep["name"], "size": dep["size"],
            "hash": None, "md5_done": False, "upload_done": False,
            "upload_bytes": 0, "skipped": False,
        } for dep in uploadable]
        with _sub_lock:
            _sub["files"]      = files_state
            _sub["md5_total"]  = len(files_state)
            _sub["md5_done"]   = 0
            _sub["sub_status"] = "md5" if files_state else "uploading"

        # ── Hash dependencies (parallel) ─────────────────────────────────────
        hash_lock = threading.Lock()
        def _hash_file(fs):
            if _sub.get("cancel"):
                raise InterruptedError("Cancelled")
            sha = _sha256_file(fs["path"])
            fs["dep"]["sha256"] = sha; fs["hash"] = sha; fs["md5_done"] = True
            with hash_lock, _sub_lock:
                _sub["md5_done"] += 1
            bpy.app.timers.register(_redraw, first_interval=0.05)
        if files_state:
            _log(f"Hashing {len(files_state)} dependencies…")
            with ThreadPoolExecutor(max_workers=min(8, len(files_state))) as pool:
                for fut in as_completed([pool.submit(_hash_file, fs) for fs in files_state]):
                    if _sub.get("cancel"):
                        raise InterruptedError("Cancelled")
                    fut.result()

        # ── Preflight dedup ──────────────────────────────────────────────────
        sha256_to_url = {}
        to_upload = list(files_state)
        if files_state:
            pf = _post("/jobs/preflight", {"assets": [{"sha256": fs["hash"]} for fs in files_state]}, token)
            missing_set = set(pf.get("missing", []))
            for fs in files_state:
                if fs["hash"] not in missing_set:
                    fs["skipped"] = True; fs["upload_done"] = True
            to_upload = [fs for fs in files_state if not fs["skipped"]]

        # ── Upload the .blend to GCS ─────────────────────────────────────────
        _set_step(1)
        _log(f"Uploading {filename} to cloud storage…")
        def _gcs_prog(frac):
            with _sub_lock:
                _sub["file_progress"] = frac; _sub["step_progress"] = frac
            bpy.app.timers.register(_redraw, first_interval=0.05)
        if _sub.get("cancel"):
            raise InterruptedError("Cancelled")
        gcs_path = _upload_blend_to_gcs(blend_path, token, progress_cb=_gcs_prog)
        _log(f"Uploaded scene → {gcs_path}")
        with _sub_lock:
            _sub["step_states"][1] = "done"

        # ── Upload dependency assets to blob (parallel) ──────────────────────
        with _sub_lock:
            _sub["sub_status"]         = "uploading"
            _sub["upload_total"]       = len(to_upload)
            _sub["upload_bytes_total"] = sum(fs["size"] for fs in to_upload)
            _sub["upload_bytes_sent"]  = 0
        upload_lock = threading.Lock()
        uploaded = 0
        def _upload_file(fs):
            nonlocal uploaded
            if _sub.get("cancel"):
                raise InterruptedError("Cancelled")
            def _prog(frac, _fs=fs):
                _fs["upload_bytes"] = int(frac * _fs["size"])
                with _sub_lock:
                    _sub["upload_bytes_sent"] = sum(f["upload_bytes"] for f in files_state)
                bpy.app.timers.register(_redraw, first_interval=0.05)
            url = _upload_asset(fs["path"], fs["hash"], token, filename=fs["name"], progress_cb=_prog)
            fs["upload_done"] = True; fs["upload_bytes"] = fs["size"]
            with upload_lock:
                uploaded += 1
                sha256_to_url[fs["hash"]] = url or ""
                with _sub_lock:
                    _sub["upload_done"] = uploaded
            bpy.app.timers.register(_redraw, first_interval=0.05)

        # Resolve cached URLs for already-deduplicated files
        for fs in files_state:
            if fs["skipped"]:
                try:
                    r = _post("/assets?action=token",
                              {"sha256": fs["hash"], "filename": fs["name"], "size_bytes": fs["size"]}, token)
                    if r.get("exists") and r.get("url"):
                        sha256_to_url[fs["hash"]] = r["url"]
                except Exception:
                    pass

        if to_upload:
            _log(f"Uploading {len(to_upload)} dependencies…")
            with ThreadPoolExecutor(max_workers=2) as pool:
                for fut in as_completed([pool.submit(_upload_file, fs) for fs in to_upload]):
                    if _sub.get("cancel"):
                        raise InterruptedError("Cancelled")
                    fut.result()

        # ── Build manifest (resolved blob URLs) ──────────────────────────────
        v  = bpy.app.version
        fr = scene_props.get("frames", "1-1").replace(" ", "").split("-")
        manifest = {
            "layout": "blender-tree-v1",
            "scene_path": next(d["rel_path"] for d in deps if d["type"] == "blend"),
            "scene":           filename,
            "blender_version": f"{v[0]}.{v[1]}.{v[2]}",
            "renderer":        scene_props.get("render_software", "Cycles"),
            "frame_start":     int(fr[0]),
            "frame_end":       int(fr[-1]) if len(fr) > 1 else int(fr[0]),
            "chunk_size":      scene_props.get("chunk_size", 1),
            "assets": [
                {"path": fs["dep"]["rel_path"], "sha256": fs["hash"],
                 "size_bytes": fs["size"], "type": fs["dep"]["type"],
                 "blob_url": sha256_to_url.get(fs["hash"], "")}
                for fs in files_state
            ],
        }

        # ── Create job (server auto-dispatches render VMs) ───────────────────
        _set_step(2)
        _log("Creating job and dispatching render VMs…")
        submit_payload = dict(payload)
        submit_payload["provider"]       = "gcp"
        submit_payload["gcs_scene_path"] = gcs_path
        submit_payload["manifest"]       = manifest
        submit_payload["assets_total"]   = len(uploadable)
        submit_payload.pop("status", None)

        result     = _post("/jobs", submit_payload, token)
        job_number = result.get("jobNumber", "?")
        job_id     = result.get("id", "")

        with _sub_lock:
            _sub["job_number"] = str(job_number)
            _sub["job_id"]     = str(job_id)
            for k in _sub["step_states"]:
                _sub["step_states"][k] = "done"
            if result.get("held"):
                _sub["credit_hold"]    = True
                _sub["credit_msg"]     = result.get("message", "No credits remaining.")
                _sub["credit_balance"] = result.get("balance", 0)
        _log(f"Job {job_number} dispatched — VMs starting…")

        with _sub_lock:
            _sub["state"]        = "COMPLETE"
            _sub["uploaded"]     = uploaded
            _sub["skipped"]      = len(files_state) - len(to_upload)
            _sub["job_progress"] = 1.0
            _sub["sub_status"]   = "done"
        bpy.app.timers.register(_redraw, first_interval=0.05)

        # Start job poller for sound/popup notification
        _maybe_start_poller(scene_props, str(job_number), token)

    except InterruptedError:
        with _sub_lock:
            _sub["state"]       = "ERROR"
            _sub["error"]       = "Cancelled"
            _sub["failed_step"] = _sub["step"]
        bpy.app.timers.register(_redraw, first_interval=0.05)

    except Exception as e:
        with _sub_lock:
            _sub["state"]       = "ERROR"
            _sub["error"]       = str(e)
            _sub["failed_step"] = _sub["step"]
        bpy.app.timers.register(_redraw, first_interval=0.05)


# ──────────────────────────────────────────────────────────────────────────────
# Dialog draw helpers
# ──────────────────────────────────────────────────────────────────────────────
_TYPE_ICON = {
    "image":   "FILE_IMAGE",
    "library": "LIBRARY_DATA_DIRECT",
    "font":    "FONT_DATA",
    "sound":   "SPEAKER",
    "cache":   "FILE_CACHE",
    "blend":   "FILE_BLEND",
}

_STEP_LABELS = {
    1: "Analyze dependencies",
    2: "Build manifest & preflight",
    3: "Submit job record",
    4: "Upload assets",
}

# GCP uses a 2-step pipeline — steps 3+4 are N/A and auto-completed
_STEP_LABELS_GCP = {
    1: "Upload .blend to cloud storage",
    2: "Create job & dispatch VMs",
    3: "—",
    4: "—",
}


def _fmt_size(size_bytes):
    if size_bytes >= 1024 * 1024 * 1024:
        return f"{size_bytes / (1024**3):.1f} GB"
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024**2):.1f} MB"
    if size_bytes >= 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes} B"


# Dependency type → short row tag + group display name (ASCII for reliable tkinter render)
_TYPE_TAG = {
    "simulation": "SIM", "extra": "FILE",
    "blend": "SCENE", "image": "IMG", "udim": "UDIM", "library": "LIB",
    "cache": "CACHE", "alembic": "CACHE", "mesh_cache": "CACHE", "vdb": "VDB",
    "font": "FONT", "sound": "SND", "movie": "MOV", "script": "TXT",
}
_TYPE_GROUP = {
    "simulation": "Simulation caches", "extra": "Extra files",
    "blend": "Scene File", "image": "Textures", "udim": "UDIM Tiles",
    "library": "Linked Libraries", "cache": "Caches", "alembic": "Caches",
    "mesh_cache": "Mesh Caches", "vdb": "Volumes", "font": "Fonts",
    "sound": "Sounds", "movie": "Movies", "script": "Scripts",
}
def _type_tag(t):   return _TYPE_TAG.get(t, "FILE")
def _type_group(t): return _TYPE_GROUP.get(t, "Other")


def _draw_validation(layout):
    """Validation tab — pre-submission checks, asset scan, and action buttons."""
    scene    = bpy.context.scene
    is_dirty = bpy.data.is_dirty

    # ── Global warnings (always shown) ───────────────────────────────────────
    any_warning = False

    if is_dirty:
        row = layout.row()
        row.alert = True
        row.label(text="Scene has unsaved changes", icon="ERROR")
        any_warning = True

    # Camera check
    cam_override = getattr(scene, "rf_camera", "").strip()
    if not cam_override and not scene.camera:
        row = layout.row()
        row.alert = True
        row.label(text="No active camera in scene", icon="ERROR")
        any_warning = True

    if any_warning:
        layout.separator(factor=0.6)

    if _sub.get("gcp_mode"):
        # ── GCP path ─────────────────────────────────────────────────────────
        blend_path = bpy.context.blend_data.filepath
        filename   = os.path.basename(blend_path) if blend_path else "untitled.blend"
        try:
            size_str = _fmt_size(os.path.getsize(blend_path)) if blend_path else "?"
        except OSError:
            size_str = "?"

        row = layout.row()
        row.scale_y = 1.2
        row.label(text="GCP Cloud Render", icon="WORLD")
        layout.separator(factor=0.8)

        box = layout.box()
        col = box.column(align=True)
        col.scale_y = 1.1
        col.label(text=f"Scene:  {filename}  ({size_str})", icon="FILE_BLEND")
        col.label(text="The .blend will be uploaded to cloud storage,")
        col.label(text="then render VMs will be dispatched automatically.")

    if _sub.get("deps"):
        # ── Shared asset scan ──────────────────────────────────────
        deps    = _sub["deps"]
        missing = [d for d in deps if not d["exists"]]
        present = [d for d in deps if d["exists"]]
        total_b = sum(d["size"] for d in present)

        row = layout.row()
        row.scale_y = 1.2
        row.label(text="Analyze Scene", icon="VIEWZOOM")
        layout.separator(factor=0.8)

        box = layout.box()
        col = box.column(align=True)
        col.scale_y = 1.1
        col.label(text=f"Found {len(deps)} assets   ({_fmt_size(total_b)} total)")
        if missing:
            row_m = col.row()
            row_m.alert = True
            row_m.label(text=f"Missing: {len(missing)} (shown in red)", icon="ERROR")
        else:
            col.label(text="All assets found on disk", icon="CHECKMARK")

        layout.separator(factor=0.5)

        box2 = layout.box()
        col2 = box2.column(align=True)
        visible = deps[:8]
        for dep in visible:
            icon = _TYPE_ICON.get(dep["type"], "FILE_BLANK")
            row  = col2.row(align=True)
            row.alert = not dep["exists"]
            row.label(text="", icon=icon)
            row.label(text=dep["name"])
            size_row = row.row()
            size_row.alignment = "RIGHT"
            if dep["exists"]:
                size_row.label(text=_fmt_size(dep["size"]))
            else:
                size_row.label(text="NOT FOUND", icon="ERROR")

        if len(deps) > 8:
            col2.label(text=f"… and {len(deps) - 8} more")

        if missing:
            layout.separator(factor=0.5)
            col_warn = layout.column()
            col_warn.alert = True
            col_warn.label(text="Resolve missing assets before submitting.", icon="ERROR")

    # ── Action buttons ────────────────────────────────────────────────────────
    layout.separator(factor=0.8)
    action = layout.row(align=True)
    action.scale_y = 1.5

    if is_dirty:
        action.operator("rf.save_and_continue",
                        text="Save Scene and Continue Submission", icon="FILE_TICK")

    if _sub.get("gcp_mode"):
        action.operator("rf.start_submission",
                        text="Upload & Submit to GCP", icon="RENDER_STILL")
    else:
        deps_now = _sub.get("deps", [])
        missing  = [d for d in deps_now if not d["exists"]]
        if not missing:
            action.operator("rf.start_submission",
                            text="Continue Submission", icon="PLAY")
        else:
            action.operator("rf.start_submission",
                            text="Recheck Dependencies", icon="PLAY")

    layout.separator(factor=0.3)
    hint = layout.row()
    hint.scale_y = 0.8
    hint.label(text="Close button below cancels.", icon="INFO")


def _progress_bar(layout, frac):
    """Draw a native Blender progress bar (3.3+) or ASCII fallback."""
    frac = max(0.0, min(1.0, frac))
    row = layout.row()
    if bpy.app.version >= (3, 3, 0):
        try:
            row.progress(factor=frac, text="")
            return
        except Exception:
            pass
    # ASCII fallback
    done = int(frac * 30)
    row.label(text="[" + "█" * done + "·" * (30 - done) + "]")


def _draw_gcp_submitting(layout):
    """GCP 2-step progress view (preserved from original)."""
    job_num = _sub.get("job_number") or "Job"

    row = layout.row()
    row.scale_y = 1.2
    row.label(text=f"Submitting {job_num}…", icon="RENDER_ANIMATION")
    layout.separator(factor=0.8)

    labels      = _STEP_LABELS_GCP
    total_steps = 2
    upload_step = 1

    for n in range(1, total_steps + 1):
        state = _sub["step_states"][n]
        if state == "done":
            icon, status = "CHECKMARK", "Done"
        elif state == "active":
            icon, status = "RENDER_ANIMATION", "Working…"
        else:
            icon, status = "BLANK1", "Waiting"
        row = layout.row(align=True)
        row.label(text="", icon=icon)
        row.label(text=f"Step {n}/{total_steps} — {labels[n]}")
        right = row.row(); right.alignment = "RIGHT"; right.label(text=status)

    if _sub["step_states"][upload_step] == "active":
        layout.separator(factor=0.6)
        detail = layout.box()
        detail.label(text=f"File {_sub['file_idx']} of {_sub['file_total']}: {_sub['file_name'] or ''}")
        fp = max(0.0, min(1.0, _sub["file_progress"]))
        _progress_bar(detail, fp)

    layout.separator(factor=0.6)
    _progress_bar(layout, max(0.0, min(1.0, _sub["step_progress"])))

    layout.separator(factor=0.6)
    log_box = layout.box(); log_col = log_box.column(align=True); log_col.scale_y = 0.85
    for line in _sub["log"][-4:]:
        log_col.label(text=line)

    layout.separator(factor=0.5)
    layout.operator("rf.cancel_submission", text="Cancel", icon="CANCEL")


def _draw_conductor_progress(layout):
    """
    Conductor-style 3-bar progress view for renderfarm submissions.
      Bar 1 (purple icon) — Jobs Progress    overall job preparation
      Bar 2 (blue icon)   — Computing MD5    parallel hash computation
      Bar 3 (green icon)  — File Upload      parallel byte upload
    Below: per-file rows with md5/upload status pills.
    """
    blend_fp   = bpy.data.filepath or "untitled.blend"
    scene_name = os.path.splitext(os.path.basename(blend_fp))[0]
    v          = bpy.app.version
    blender_str = f"Blender {v[0]}.{v[1]}.{v[2]}"

    md5_total  = max(1, _sub.get("md5_total", 1))
    md5_done   = _sub.get("md5_done", 0)
    ubt        = _sub.get("upload_bytes_total", 0)
    ubs        = _sub.get("upload_bytes_sent",  0)
    jp         = max(0.0, min(1.0, _sub.get("job_progress", 0.0)))
    md5_frac   = md5_done / md5_total
    up_frac    = (ubs / ubt) if ubt > 0 else 0.0
    up_frac    = max(0.0, min(1.0, up_frac))

    def _bar(lyt, frac, label, pct_str, color_icon):
        box = lyt.box()
        hdr = box.row()
        # Colored square icon as visual color indicator
        hdr.label(text="", icon=color_icon)
        hdr.label(text=label)
        right = hdr.row(); right.alignment = "RIGHT"
        right.label(text=pct_str)
        _progress_bar(box, frac)

    # Bar 1 — Jobs Progress (SEQUENCE_COLOR_05 ≈ violet/purple)
    _bar(layout, jp,
         f"Jobs Progress: 1/1 – {blender_str} Linux Render {scene_name}",
         f"{jp * 100:.1f}%",
         "SEQUENCE_COLOR_05")

    # Bar 2 — Computing MD5 (SEQUENCE_COLOR_04 ≈ blue)
    _bar(layout, md5_frac,
         f"Computing MD5: {md5_done}/{md5_total}",
         f"{md5_frac * 100:.1f}%",
         "SEQUENCE_COLOR_04")

    # Bar 3 — File Upload (SEQUENCE_COLOR_03 ≈ green)
    _bar(layout, up_frac,
         "File Upload",
         f"{up_frac * 100:.1f}%",
         "SEQUENCE_COLOR_03")

    # ── Per-file list ─────────────────────────────────────────────────────────
    files = _sub.get("files", [])
    if files:
        layout.separator(factor=0.4)
        scroll = layout.box()
        col    = scroll.column(align=True)
        col.scale_y = 0.88
        for fs in files:
            row  = col.row(align=True)
            ext  = os.path.splitext(fs.get("name", ""))[1].lower()
            icon = "FILE_BLEND" if ext == ".blend" else (
                   "IMAGE_DATA" if ext in (".png", ".jpg", ".jpeg", ".exr", ".hdr", ".tiff", ".tga") else
                   "FILE_BLANK")
            row.label(text=fs.get("path", fs.get("name", "")), icon=icon)
            pill = row.row(align=True)
            pill.alignment = "RIGHT"
            if fs.get("skipped"):
                pill.label(text="Cached", icon="MODIFIER_DATA")
            elif fs.get("upload_done"):
                pill.label(text="  100%", icon="SEQUENCE_COLOR_03")   # green pill
            elif fs.get("md5_done"):
                # Uploading — show live byte percentage
                fsz = fs.get("size", 1) or 1
                pct = int(100 * fs.get("upload_bytes", 0) / fsz)
                pill.label(text=f"  {pct}%", icon="SEQUENCE_COLOR_04")  # blue pill
            else:
                pill.label(text="  —", icon="TEMP")

    layout.separator(factor=0.5)
    layout.operator("rf.cancel_submission", text="Cancel", icon="CANCEL")


def _draw_submitting(layout):
    """Dispatcher: GCP uses the simple 2-step view; renderfarm uses Conductor-style 3-bar view."""
    if _sub.get("gcp_mode"):
        _draw_gcp_submitting(layout)
    else:
        _draw_conductor_progress(layout)


def _draw_complete(layout):
    """
    Conductor-style Response tab — success.
    Single job-submitted line (top-left) + 'Go to dashboard' button (top-right).
    The rest of the content area is empty. Footer 'Close' is the dialog's own button.
    """
    job_num_raw = _sub.get("job_number", "0")
    try:
        job_padded = str(int(job_num_raw)).zfill(5)
    except (ValueError, TypeError):
        job_padded = str(job_num_raw).zfill(5)

    blender_ver = _sub.get("blender_ver_str", "")
    if not blender_ver:
        _v = bpy.app.version
        blender_ver = f"Blender {_v[0]}.{_v[1]}.{_v[2]}"

    scene_name = os.path.splitext(
        os.path.basename(bpy.data.filepath or "untitled.blend")
    )[0]

    job_line = f"Job submitted – {blender_ver} Linux Render {scene_name} ({job_padded})"

    # ── Content area ──────────────────────────────────────────────────────────
    box = layout.box()
    row = box.row(align=False)
    # Job line — left aligned, no icon
    row.label(text=job_line)
    # 'Go to dashboard' — right aligned, outlined look via operator button
    right = row.row()
    right.alignment = "RIGHT"
    right.operator("rf.open_dashboard", text="Go to dashboard")

    # Empty space to fill the content area (mirrors the real Conductor dialog)
    box.separator(factor=14.0)


def _draw_error(layout):
    """
    Conductor-style Response tab — failure.
    Single red 'Submission failed' line. No dashboard button. No retry button.
    """
    err_text = _sub.get("error", "Unknown error")
    # Trim to one line for the label; full text available in Blender's console
    first_line = err_text.split("\n")[0][:200]

    box = layout.box()
    row = box.row()
    row.alert = True
    row.label(text=f"Submission failed – {first_line}")

    # Empty space to match dialog height
    box.separator(factor=14.0)


# ──────────────────────────────────────────────────────────────────────────────
# Operators — Connection
# ──────────────────────────────────────────────────────────────────────────────
class RF_OT_Connect(Operator):
    bl_idname      = "rf.connect"
    bl_label       = "Connect"
    bl_description = "Open your browser to sign in to Renderfarm."

    def execute(self, context):
        scene = context.scene
        scene.rf_status_msg  = "Waiting for browser sign-in…"
        scene.rf_status_type = "INFO"
        _start_auth_server()
        url = f"{WEB_BASE}/login?port={CALLBACK_PORT}"
        webbrowser.open(url)
        self.report({"INFO"}, "Browser opened — sign in to connect Blender.")
        return {"FINISHED"}


class RF_OT_Disconnect(Operator):
    bl_idname      = "rf.disconnect"
    bl_label       = "Disconnect"
    bl_description = "Sign out and disconnect Blender from Renderfarm."

    def execute(self, context):
        prefs = context.preferences.addons[__name__].preferences
        prefs.access_token = ""
        prefs.user_email   = ""
        _clear_token()
        _stop_auth_server()
        context.scene.rf_status_msg  = ""
        context.scene.rf_status_type = "INFO"
        return {"FINISHED"}


class RF_OT_PreviewScript(Operator):
    bl_idname      = "rf.preview_script"
    bl_label       = "Preview Script"
    bl_description = "Export the job payload as JSON and open it."

    def execute(self, context):
        payload   = _build_payload(context)
        json_data = json.dumps(payload, indent=4)
        try:
            fp   = bpy.context.blend_data.filepath
            name = os.path.splitext(os.path.basename(fp))[0] if fp else "renderfarm_job"
            out  = os.path.join(os.path.dirname(fp) if fp else os.path.expanduser("~"), f"{name}.json")
            with open(out, "w") as f:
                f.write(json_data)
            if sys.platform.startswith("win"):
                os.startfile(out)
            elif sys.platform == "darwin":
                import subprocess; subprocess.call(["open", out])
            else:
                import subprocess; subprocess.call(["xdg-open", out])
        except Exception as e:
            self.report({"WARNING"}, f"Could not open file: {e}")
        return {"FINISHED"}


# ──────────────────────────────────────────────────────────────────────────────
# Sound player + job poller for completion notifications
# ──────────────────────────────────────────────────────────────────────────────

import wave as _wave
import struct as _struct
import math as _math


def _ensure_sounds():
    """Generate WAV notification sounds programmatically on first run."""
    sounds_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sounds")
    os.makedirs(sounds_dir, exist_ok=True)

    def _write_wav(path, notes):
        SR = 44100
        frames = []
        for freq, t_start, t_dur, amp, decay in notes:
            n_start = int(t_start * SR)
            n_end   = int((t_start + t_dur) * SR)
            for i in range(n_start, n_end):
                t       = (i - n_start) / SR
                env     = _math.exp(-t * decay)
                sample  = int(amp * env * _math.sin(2 * _math.pi * freq * t))
                frames.append(_struct.pack('<h', max(-32767, min(32767, sample))))
        # Pad to full duration so notes overlap cleanly
        total = int(max(t + t_dur for _, t, t_dur, __, ___ in notes) * SR + 0.05 * SR)
        while len(frames) < total:
            frames.append(_struct.pack('<h', 0))
        with _wave.open(path, 'w') as f:
            f.setnchannels(1); f.setsampwidth(2); f.setframerate(SR)
            f.writeframes(b''.join(frames))

    success = os.path.join(sounds_dir, "render_complete.wav")
    if not os.path.exists(success):
        # C5 → E5 → G5 ascending chime
        _write_wav(success, [
            (523, 0.00, 0.50, 28000, 3.5),
            (659, 0.28, 0.50, 28000, 3.5),
            (784, 0.56, 0.70, 28000, 2.8),
        ])

    failed = os.path.join(sounds_dir, "render_failed.wav")
    if not os.path.exists(failed):
        # Two descending soft tones
        _write_wav(failed, [
            (400, 0.00, 0.35, 20000, 4.5),
            (300, 0.32, 0.55, 18000, 3.5),
        ])


def _get_sound_file(status):
    name = "render_complete.wav" if status == "success" else "render_failed.wav"
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sounds", name)
    return path if os.path.exists(path) else None


def _get_user_email():
    try:
        prefs = bpy.context.preferences.addons[__name__].preferences
        return getattr(prefs, "user_email", "") or ""
    except Exception:
        return ""


class RF_SoundPlayer:
    """Cross-platform notification sound playback."""

    @staticmethod
    def play(status="success"):
        import platform, subprocess
        system = platform.system()
        sf = _get_sound_file(status)
        if system == "Windows":
            try:
                import winsound
                if sf:
                    winsound.PlaySound(sf, winsound.SND_FILENAME | winsound.SND_ASYNC)
                else:
                    winsound.MessageBeep(winsound.MB_ICONASTERISK if status == "success" else winsound.MB_ICONHAND)
            except Exception:
                pass
        elif system == "Darwin":
            fallback = "/System/Library/Sounds/Glass.aiff" if status == "success" else "/System/Library/Sounds/Basso.aiff"
            target = sf if sf else fallback
            subprocess.Popen(["afplay", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            if sf:
                for player in ["paplay", "aplay", "ffplay"]:
                    try:
                        subprocess.Popen([player, sf], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        return
                    except FileNotFoundError:
                        continue
            print("\a", end="", flush=True)


def _get_poll_interval(frame_count):
    if frame_count <= 10:   return 15.0
    if frame_count <= 100:  return 30.0
    if frame_count <= 500:  return 60.0
    return 120.0


class RF_JobPoller:
    """Polls server for job status after submission; triggers sound + Blender popup on completion."""

    def __init__(self, job_number, notify_on, token, frame_count=1, job_title=""):
        self.job_number  = str(job_number)
        self.notify_on   = notify_on
        self.token       = token
        self.interval    = _get_poll_interval(frame_count)
        self.job_title   = job_title
        self.poll_count  = 0
        self.max_polls   = int(6 * 3600 / max(1, self.interval))
        self.notified    = False

    def start(self):
        bpy.app.timers.register(self._poll, first_interval=self.interval)

    def _poll(self):
        if self.notified or self.poll_count >= self.max_polls:
            return None
        self.poll_count += 1
        threading.Thread(target=self._check, daemon=True).start()
        return self.interval

    def _check(self):
        try:
            import urllib.request, json as _json
            url = f"{WEB_BASE}/api/jobs/{self.job_number}"
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.token}"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = _json.loads(resp.read())
            status = data.get("status", "")
            should = (
                (self.notify_on == "SUCCESS" and status == "success") or
                (self.notify_on == "FAILURE" and status in ("failed", "error")) or
                (self.notify_on == "BOTH"    and status in ("success", "failed", "error"))
            )
            if should and not self.notified:
                self.notified = True
                s = "success" if status == "success" else "failed"
                bpy.app.timers.register(lambda: self._notify(s), first_interval=0.05)
        except Exception as e:
            print(f"[RF Poller] {e}")

    def _notify(self, status):
        threading.Thread(target=lambda: RF_SoundPlayer.play(status), daemon=True).start()
        title_str = self.job_title or f"Job {self.job_number}"
        icon = "CHECKMARK" if status == "success" else "ERROR"
        msg  = f"✓ Render complete: {title_str}" if status == "success" else f"✗ Render failed: {title_str}"
        def _popup():
            try:
                bpy.context.window_manager.popup_menu(
                    lambda s, c: s.layout.label(text=msg, icon=icon),
                    title="Renderfarm Notification", icon="INFO"
                )
            except Exception:
                pass
            return None
        bpy.app.timers.register(_popup, first_interval=0.1)
        return None


def _maybe_start_poller(scene_props, job_number, token):
    """Start job poller if sound notification is enabled for this job."""
    try:
        notifs = scene_props.get("notifications", {}) if isinstance(scene_props, dict) else {}
        if not notifs.get("sound", False):
            return
        notify_on  = notifs.get("notify_on", "BOTH")
        frame_count = 1
        try:
            frames_str = scene_props.get("frames", "1-1") if isinstance(scene_props, dict) else "1-1"
            parts = str(frames_str).replace(" ", "").split("-")
            frame_count = abs(int(parts[-1]) - int(parts[0])) + 1 if len(parts) == 2 else 1
        except Exception:
            pass
        title = scene_props.get("title", "") if isinstance(scene_props, dict) else ""
        poller = RF_JobPoller(job_number, notify_on, token, frame_count, title)
        poller.start()
    except Exception as e:
        print(f"[RF] Poller start error: {e}")


class RF_OT_PreviewSound(Operator):
    bl_idname = "rf.preview_sound"
    bl_label  = "Preview Sound"
    bl_description = "Play the notification sound as a preview"

    def execute(self, context):
        threading.Thread(target=lambda: RF_SoundPlayer.play("success"), daemon=True).start()
        self.report({"INFO"}, "Playing preview sound…")
        return {"FINISHED"}


# ──────────────────────────────────────────────────────────────────────────────
# Standalone tkinter submission window
# ──────────────────────────────────────────────────────────────────────────────

try:
    import tkinter as _tk
    _TK_AVAILABLE = True
except ImportError:
    _TK_AVAILABLE = False


class SubmissionWindow:
    """
    Standalone OS-level window for the render submission dialog.
    Runs on its own daemon thread so Blender stays fully responsive.
    Matches the Conductor Submission window layout exactly:
      Tab bar: Validation | Progress | Response
      Footer:  Close | Save Scene and Continue Submission | Continue Submission
    """

    # ── colors ────────────────────────────────────────────────────────────────
    BG         = "#2b2b2b"
    CONTENT_BG = "#1e1e1e"
    TAB_BG     = "#333333"
    ACTIVE_TAB = "#444444"
    BTN_BG     = "#3a3a3a"
    WARN_BG    = "#2a2416"
    FG         = "#cccccc"
    FG_DIM     = "#aaaaaa"
    FG_WARN    = "#dddddd"
    ORANGE     = "#e8a020"
    BAR_TRACK  = "#111111"
    BAR_JOB    = "#7c6fd8"   # purple
    BAR_MD5    = "#378ADD"   # blue
    BAR_UP     = "#1D9E75"   # green
    RED        = "#e05555"
    GREEN      = "#5DCAA5"

    def __init__(self, validation_info: dict):
        """
        validation_info keys:
          is_dirty   bool    – scene has unsaved changes
          no_camera  bool    – no active camera
          dep_count  int     – total assets found
          missing    list    – list of missing asset dicts (name, path)
          deps       list    – full dep list (name, size, exists)
          gcp_mode   bool    – GCP submission path
        """
        self.vi      = validation_info
        self.root    = None
        self._closed = False

    # ── public API ────────────────────────────────────────────────────────────

    def open(self):
        t = threading.Thread(target=self._run, daemon=True)
        t.start()

    def close(self):
        if self.root and not self._closed:
            self.root.after(0, self._destroy)

    # ── thread entry point ────────────────────────────────────────────────────

    def _run(self):
        self.root = _tk.Tk()
        self._build()
        self._poll()               # start state-poll loop
        self.root.mainloop()

    # ── window construction ───────────────────────────────────────────────────

    def _build(self):
        r = self.root
        r.title("Renderfarm Submission")
        r.configure(bg=self.BG)
        r.minsize(600, 420)
        r.resizable(True, True)
        r.attributes("-topmost", True)

        # Centre on screen
        r.update_idletasks()
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        w, h   = 740, 520
        r.geometry(f"{w}x{h}+{(sw-w)//2}+{(sh-h)//2}")
        r.protocol("WM_DELETE_WINDOW", self._on_close_btn)

        # ── tab bar ───────────────────────────────────────────────────────────
        tab_bar = _tk.Frame(r, bg=self.TAB_BG, height=34)
        tab_bar.pack(fill="x", side="top")
        tab_bar.pack_propagate(False)
        self._tab_btns = {}
        for name in ("Validation", "Progress", "Response"):
            b = _tk.Button(
                tab_bar, text=name,
                bg=self.TAB_BG, fg=self.FG,
                relief="flat", padx=16, pady=6,
                font=("Segoe UI", 9), cursor="hand2",
                activebackground=self.ACTIVE_TAB, activeforeground="#fff",
                command=lambda n=name.lower(): self._switch(n),
            )
            b.pack(side="left")
            self._tab_btns[name.lower()] = b

        # ── content area ──────────────────────────────────────────────────────
        self._content = _tk.Frame(r, bg=self.CONTENT_BG)
        self._content.pack(fill="both", expand=True, padx=10, pady=(4, 4))

        self._build_validation_frame()
        self._build_progress_frame()
        self._build_response_frame()

        # ── footer ────────────────────────────────────────────────────────────
        footer = _tk.Frame(r, bg=self.BG)
        footer.pack(fill="x", side="bottom", padx=10, pady=8)
        self._footer = footer

        self._build_validation_footer(footer)
        self._build_progress_footer(footer)
        self._build_response_footer(footer)

        # Start on validation tab
        self._switch("validation")

    # ── validation tab ────────────────────────────────────────────────────────

    def _build_validation_frame(self):
        f = _tk.Frame(self._content, bg=self.CONTENT_BG)
        self._val_frame = f
        vi = self.vi

        warnings = []
        if vi.get("is_dirty"):
            warnings.append(
                ("Save Scene Before Submission",
                 "The scene contains unsaved modifications. To include recent changes "
                 "select 'Save Scene and Continue Submission'. If you prefer to proceed "
                 "without saving, choose 'Continue Submission'.")
            )
        if vi.get("no_camera"):
            warnings.append(("No Active Camera", "No camera is set as the active scene camera."))

        if warnings:
            for title, body in warnings:
                box = _tk.Frame(f, bg=self.WARN_BG)
                box.pack(fill="x", padx=16, pady=(12, 4))
                inner = _tk.Frame(box, bg=self.WARN_BG)
                inner.pack(fill="x", padx=12, pady=10)
                _tk.Label(inner, text="!", fg=self.ORANGE, bg=self.WARN_BG,
                          font=("Segoe UI", 18, "bold"), width=2).pack(side="left", anchor="n")
                tf = _tk.Frame(inner, bg=self.WARN_BG)
                tf.pack(side="left", fill="x", expand=True, padx=(8, 0))
                _tk.Label(tf, text=f"[{title}]:", fg=self.FG_WARN, bg=self.WARN_BG,
                          font=("Segoe UI", 9, "bold"), anchor="w", justify="left").pack(fill="x")
                _tk.Label(tf, text=body, fg=self.FG_DIM, bg=self.WARN_BG,
                          font=("Segoe UI", 9), anchor="w", justify="left",
                          wraplength=580).pack(fill="x", pady=(3, 0))

        # Asset summary — grouped by type, with a missing-files panel.
        deps    = vi.get("deps", [])
        present = [d for d in deps if d.get("exists")]
        missing = [d for d in deps if not d.get("exists")] or vi.get("missing", [])
        if deps:
            total_bytes = sum(d.get("size", 0) for d in present)
            _tk.Label(f, text=f"Found {len(present)} files  ({_fmt_size(total_bytes)} total)"
                              + (f"  —  {len(missing)} missing" if missing else "  —  all found"),
                      fg=self.FG_DIM, bg=self.CONTENT_BG, font=("Segoe UI", 9, "bold"),
                      anchor="w").pack(fill="x", padx=16, pady=(8, 4))

            list_frame = _tk.Frame(f, bg="#252525")
            list_frame.pack(fill="x", padx=16, pady=(0, 8))

            # Group present files by type
            groups = {}
            for d in present:
                groups.setdefault(d.get("type", "file"), []).append(d)

            for gtype in sorted(groups, key=lambda t: _type_group(t)):
                items = groups[gtype]
                gsize = sum(d.get("size", 0) for d in items)
                _tk.Label(list_frame,
                          text=f"{_type_group(gtype).upper()} ({len(items)}) · {_fmt_size(gsize)}",
                          fg="#7fb0ff", bg="#252525", font=("Segoe UI", 8, "bold"),
                          anchor="w").pack(fill="x", padx=8, pady=(6, 1))
                for dep in items[:6]:
                    row = _tk.Frame(list_frame, bg="#252525")
                    row.pack(fill="x", padx=14, pady=1)
                    _tk.Label(row, text=f"[{_type_tag(gtype)}] {dep.get('name','')}",
                              fg=self.FG, bg="#252525", font=("Segoe UI", 8),
                              anchor="w").pack(side="left", fill="x", expand=True)
                    _tk.Label(row, text=_fmt_size(dep.get("size", 0)), fg=self.FG_DIM,
                              bg="#252525", font=("Segoe UI", 8), anchor="e").pack(side="right")
                if len(items) > 6:
                    _tk.Label(list_frame, text=f"      … and {len(items)-6} more",
                              fg=self.FG_DIM, bg="#252525", font=("Segoe UI", 8),
                              anchor="w").pack(fill="x", padx=14)

            # Missing-files panel
            if missing:
                mf = _tk.Frame(f, bg="#3a2020")
                mf.pack(fill="x", padx=16, pady=(0, 8))
                _tk.Label(mf, text=f"⚠ {len(missing)} missing file(s) — must be resolved; "
                                   f"render may fail if required",
                          fg="#ff9b9b", bg="#3a2020", font=("Segoe UI", 8, "bold"),
                          anchor="w", justify="left", wraplength=580).pack(fill="x", padx=8, pady=(6, 2))
                for dep in missing[:8]:
                    ref = dep.get("referenced_by") or dep.get("type", "")
                    _tk.Label(mf, text=f"✗ {dep.get('rel_path', dep.get('name',''))}  ({ref})",
                              fg="#e05555", bg="#3a2020", font=("Segoe UI", 8),
                              anchor="w", justify="left", wraplength=580).pack(fill="x", padx=14, pady=1)
                if len(missing) > 8:
                    _tk.Label(mf, text=f"      … and {len(missing)-8} more", fg="#e05555",
                              bg="#3a2020", font=("Segoe UI", 8), anchor="w").pack(fill="x", padx=14, pady=(0, 4))

    def _build_validation_footer(self, parent):
        f = _tk.Frame(parent, bg=self.BG)
        self._val_footer = f
        vi = self.vi

        def _btn(text, cmd):
            return _tk.Button(f, text=text, bg=self.BTN_BG, fg=self.FG,
                              relief="flat", padx=16, pady=7, font=("Segoe UI", 9),
                              cursor="hand2", activebackground="#4a4a4a",
                              command=cmd)

        _btn("Close", self._on_close_btn).pack(side="left", expand=True, fill="x", padx=(0, 3))
        if vi.get("is_dirty"):
            _btn("Save Scene and Continue Submission",
                 self._on_save_and_continue).pack(side="left", expand=True, fill="x", padx=3)
        _btn("Continue Submission",
             self._on_continue).pack(side="left", expand=True, fill="x", padx=(3, 0))

    # ── progress tab ──────────────────────────────────────────────────────────

    def _build_progress_frame(self):
        f = _tk.Frame(self._content, bg=self.CONTENT_BG)
        self._prog_frame = f

        bars = _tk.Frame(f, bg=self.CONTENT_BG)
        bars.pack(fill="x", padx=16, pady=12)

        def _bar_widget(parent, label_text, color):
            lf = _tk.Frame(parent, bg=self.CONTENT_BG)
            lf.pack(fill="x", pady=(0, 2))
            lbl = _tk.Label(lf, text=label_text, fg=self.FG, bg=self.CONTENT_BG,
                            font=("Segoe UI", 9), anchor="w")
            lbl.pack(side="left", fill="x", expand=True)
            pct_lbl = _tk.Label(lf, text="0.0%", fg=self.FG_DIM, bg=self.CONTENT_BG,
                                 font=("Segoe UI", 9))
            pct_lbl.pack(side="right")
            track = _tk.Frame(parent, bg=self.BAR_TRACK, height=8)
            track.pack(fill="x", pady=(0, 10))
            track.pack_propagate(False)
            fill = _tk.Frame(track, bg=color, height=8)
            fill.place(relx=0, rely=0, relwidth=0.0, relheight=1.0)
            return lbl, pct_lbl, fill

        self._job_lbl,    self._job_pct,    self._job_fill    = _bar_widget(bars, "Jobs Progress: 0/1", self.BAR_JOB)
        self._md5_lbl,    self._md5_pct,    self._md5_fill    = _bar_widget(bars, "Computing MD5: 0/0", self.BAR_MD5)
        self._up_lbl,     self._up_pct,     self._up_fill     = _bar_widget(bars, "File Upload",        self.BAR_UP)

        # File list area (scrollable-ish via canvas)
        self._files_frame = _tk.Frame(f, bg=self.CONTENT_BG)
        self._files_frame.pack(fill="both", expand=True, padx=16, pady=(0, 4))

    def _build_progress_footer(self, parent):
        f = _tk.Frame(parent, bg=self.BG)
        self._prog_footer = f
        self._cancel_btn = _tk.Button(
            f, text="Cancel", bg=self.BTN_BG, fg=self.FG,
            relief="flat", padx=16, pady=7, font=("Segoe UI", 9),
            cursor="hand2", activebackground="#4a4a4a",
            command=self._on_cancel)
        self._cancel_btn.pack(fill="x")

    # ── response tab ──────────────────────────────────────────────────────────

    def _build_response_frame(self):
        f = _tk.Frame(self._content, bg=self.CONTENT_BG)
        self._resp_frame = f
        self._resp_lbl = _tk.Label(
            f, text="", fg=self.FG, bg=self.CONTENT_BG,
            font=("Segoe UI", 10), anchor="nw", justify="left", wraplength=680)
        self._resp_lbl.pack(fill="x", padx=20, pady=20, anchor="nw")
        self._dash_btn = _tk.Button(
            f, text="Go to dashboard", bg=self.BTN_BG, fg=self.FG,
            relief="flat", padx=12, pady=5, font=("Segoe UI", 9),
            cursor="hand2", command=self._open_dashboard)
        self._dash_btn.place(relx=1.0, x=-16, y=16, anchor="ne")
        self._dashboard_url = ""

    def _build_response_footer(self, parent):
        f = _tk.Frame(parent, bg=self.BG)
        self._resp_footer = f
        _tk.Button(f, text="Close", bg=self.BTN_BG, fg=self.FG,
                   relief="flat", padx=16, pady=7, font=("Segoe UI", 9),
                   cursor="hand2", activebackground="#4a4a4a",
                   command=self._on_close_btn).pack(fill="x")

    # ── tab switching ─────────────────────────────────────────────────────────

    def _switch(self, tab):
        for frame in (self._val_frame, self._prog_frame, self._resp_frame):
            frame.pack_forget()
        for footer in (self._val_footer, self._prog_footer, self._resp_footer):
            footer.pack_forget()

        if tab == "validation":
            self._val_frame.pack(fill="both", expand=True)
            self._val_footer.pack(fill="x")
        elif tab == "progress":
            self._prog_frame.pack(fill="both", expand=True)
            self._prog_footer.pack(fill="x")
        elif tab == "response":
            self._resp_frame.pack(fill="both", expand=True)
            self._resp_footer.pack(fill="x")

        self._current_tab = tab
        for name, btn in self._tab_btns.items():
            if name == tab:
                btn.configure(bg=self.ACTIVE_TAB, fg="#ffffff", relief="sunken")
            else:
                btn.configure(bg=self.TAB_BG, fg=self.FG, relief="flat")

    # ── state polling (runs every 150 ms on tkinter thread) ───────────────────

    def _poll(self):
        if self._closed or not self.root:
            return
        try:
            state = _sub.get("state", "IDLE")

            if state == "SUBMITTING":
                if getattr(self, "_current_tab", "") != "progress":
                    self._switch("progress")
                self._refresh_progress()

            elif state in ("COMPLETE", "ERROR"):
                if getattr(self, "_current_tab", "") != "response":
                    self._populate_response(state)
                    self._switch("response")
        except Exception:
            pass
        self.root.after(150, self._poll)

    def _refresh_progress(self):
        with _sub_lock:
            md5_total = max(1, _sub.get("md5_total", 1))
            md5_done  = _sub.get("md5_done", 0)
            ubt       = _sub.get("upload_bytes_total", 0)
            ubs       = _sub.get("upload_bytes_sent",  0)
            jp        = max(0.0, min(1.0, _sub.get("job_progress", 0.0)))
            files     = list(_sub.get("files", []))

        md5_frac = md5_done / md5_total
        up_frac  = (ubs / ubt) if ubt > 0 else 0.0
        up_frac  = max(0.0, min(1.0, up_frac))

        blend_fp   = bpy.data.filepath or "untitled.blend"
        scene_name = os.path.splitext(os.path.basename(blend_fp))[0]
        v          = bpy.app.version
        blender_str = f"Blender {v[0]}.{v[1]}.{v[2]}"

        self._job_lbl.configure(text=f"Jobs Progress: 1/1 – {blender_str} Linux Render {scene_name}")
        self._job_pct.configure(text=f"{jp*100:.1f}%")
        self._job_fill.place(relwidth=jp)

        self._md5_lbl.configure(text=f"Computing MD5: {md5_done}/{md5_total}")
        self._md5_pct.configure(text=f"{md5_frac*100:.1f}%")
        self._md5_fill.place(relwidth=md5_frac)

        self._up_lbl.configure(text="File Upload")
        self._up_pct.configure(text=f"{up_frac*100:.1f}%")
        self._up_fill.place(relwidth=up_frac)

        # Rebuild file rows only when count changes to avoid flicker.
        # Sort by type so same-type files cluster; prefix each row with a type tag.
        files = sorted(files, key=lambda fs: (_type_group(fs.get("dep", {}).get("type", "")),
                                              fs.get("name", "")))
        existing = self._files_frame.winfo_children()
        if len(existing) != len(files):
            for w in existing:
                w.destroy()
            for fs in files:
                ftype = fs.get("dep", {}).get("type", "file")
                row = _tk.Frame(self._files_frame, bg=self.CONTENT_BG)
                row.pack(fill="x", pady=1)
                _tk.Label(row, text=f"[{_type_tag(ftype)}] {fs.get('name', '')}",
                          fg=self.FG_DIM, bg=self.CONTENT_BG,
                          font=("Segoe UI", 8), anchor="w").pack(side="left", fill="x", expand=True)
                if fs.get("skipped"):
                    pill, pill_bg = "Cached",  "#333333"
                elif fs.get("upload_done"):
                    pill, pill_bg = "100%",    "#1D6B3A"
                elif fs.get("md5_done"):
                    fsz = fs.get("size", 1) or 1
                    pct = int(100 * fs.get("upload_bytes", 0) / fsz)
                    pill, pill_bg = f"{pct}%", "#1a3a6b"
                else:
                    pill, pill_bg = "—",       "#333333"
                _tk.Label(row, text=pill, fg=self.FG, bg=pill_bg,
                          font=("Segoe UI", 8, "bold"), padx=6, pady=1).pack(side="right")

    def _populate_response(self, state):
        if state == "COMPLETE":
            job_raw = _sub.get("job_number", "0")
            try:
                job_padded = str(int(job_raw)).zfill(5)
            except (ValueError, TypeError):
                job_padded = str(job_raw)

            # Credit hold — files uploaded but job is waiting for credits
            if _sub.get("credit_hold"):
                balance = _sub.get("credit_balance", 0)
                msg = _sub.get("credit_msg", "No credits remaining.")
                text = (
                    f"⚠  Files uploaded — Job {job_padded} is ON HOLD\n\n"
                    f"{msg}\n\n"
                    f"Current balance: ${float(balance):.2f}\n\n"
                    f"Add credits on your dashboard then Unhold the job to start rendering.\n"
                    f"An email has been sent to your account with instructions."
                )
                self._resp_lbl.configure(fg="#e8a020", text=text)
                self._dashboard_url = f"{WEB_BASE}/billing"
                self._dash_btn.configure(text="Add Credits →")
                self._dash_btn.pack(side="right", padx=16, pady=16)
            else:
                ver = _sub.get("blender_ver_str", "") or f"Blender {'.'.join(str(x) for x in bpy.app.version)}"
                scene = os.path.splitext(os.path.basename(bpy.data.filepath or "untitled.blend"))[0]
                text  = f"Job submitted – {ver} Linux Render {scene} ({job_padded})"
                self._resp_lbl.configure(fg=self.FG, text=text)
                self._dashboard_url = f"{WEB_BASE}/jobs/{job_padded}"
                self._dash_btn.configure(text="Go to dashboard")
                self._dash_btn.pack(side="right", padx=16, pady=16)
        else:
            err = _sub.get("error", "Unknown error").split("\n")[0][:200]
            self._resp_lbl.configure(fg=self.RED, text=f"Submission failed — {err}")
            self._dash_btn.pack_forget()

    # ── button callbacks ──────────────────────────────────────────────────────

    def _on_save_and_continue(self):
        self._switch("progress")
        def _do():
            bpy.ops.wm.save_mainfile()
            bpy.ops.rf.start_submission()
            return None
        bpy.app.timers.register(_do, first_interval=0.05)

    def _on_continue(self):
        self._switch("progress")
        def _do():
            bpy.ops.rf.start_submission()
            return None
        bpy.app.timers.register(_do, first_interval=0.05)

    def _on_cancel(self):
        with _sub_lock:
            _sub["cancel"] = True
        self._cancel_btn.configure(text="Cancelling…", state="disabled")

    def _on_close_btn(self):
        self._destroy()

    def _open_dashboard(self):
        import webbrowser as _wb
        _wb.open(self._dashboard_url or WEB_BASE)

    def _destroy(self):
        self._closed = True
        if self.root:
            try:
                self.root.destroy()
            except Exception:
                pass
            self.root = None


# ──────────────────────────────────────────────────────────────────────────────
# Operators — Submission pipeline
# ──────────────────────────────────────────────────────────────────────────────

class RF_OT_Submit(Operator):
    bl_idname      = "rf.submit"
    bl_label       = "Submit"
    bl_description = "Scan scene, upload assets, and submit the render job."

    active_tab: bpy.props.EnumProperty(
        items=[
            ("validation", "Validation", "Pre-submission checks and asset scan"),
            ("progress",   "Progress",   "Submission progress and upload status"),
            ("response",   "Response",   "Submission result and job details"),
        ],
        default="validation",
    )

    def invoke(self, context, event):
        # ── Reset state ──────────────────────────────────────────────────────
        with _sub_lock:
            _sub["state"]       = "IDLE"
            _sub["deps"]        = []
            _sub["missing"]     = []
            _sub["step"]        = 0
            _sub["step_states"] = {1: "pending", 2: "pending", 3: "pending", 4: "pending"}
            _sub["step_progress"] = 0.0
            _sub["file_idx"]    = 0
            _sub["file_total"]  = 0
            _sub["file_name"]   = ""
            _sub["file_progress"] = 0.0
            _sub["log"]         = []
            _sub["job_number"]  = ""
            _sub["job_id"]      = ""
            _sub["uploaded"]    = 0
            _sub["skipped"]     = 0
            _sub["error"]       = ""
            _sub["failed_step"] = 0
            _sub["cancel"]         = False
            _sub["gcp_mode"]       = False
            _sub["credit_hold"]    = False
            _sub["credit_msg"]     = ""
            _sub["credit_balance"] = 0
            _sub["frame_spec"]     = ""
            _sub["frame_count"]    = ""
            _sub["task_count"]     = ""
            _sub["scout_task_count"] = ""
            _sub["blender_ver_str"]  = ""
            # Conductor 3-bar fields
            _sub["sub_status"]         = "idle"
            _sub["md5_total"]          = 0
            _sub["md5_done"]           = 0
            _sub["upload_total"]       = 0
            _sub["upload_done"]        = 0
            _sub["upload_bytes_total"] = 0
            _sub["upload_bytes_sent"]  = 0
            _sub["job_progress"]       = 0.0
            _sub["files"]              = []

        # Pre-flight validation
        token      = _get_token()
        blend_path = bpy.context.blend_data.filepath

        if not token:
            self.report({"ERROR"}, "Not connected — click Connect first.")
            return {"CANCELLED"}
        if not blend_path:
            self.report({"ERROR"}, "Please save your .blend file before submitting.")
            return {"CANCELLED"}
        scene = context.scene
        if scene.rf_project in ("none", "", None):
            self.report({"ERROR"}, "No active project selected. Create one in Admin → Projects first.")
            return {"CANCELLED"}

        provider = scene.rf_provider

        deps = _scan_deps()
        with _sub_lock:
            _sub["gcp_mode"] = provider == "gcp"
            _sub["deps"] = deps
            _sub["missing"] = [d for d in deps if not d["exists"]]
            _sub["state"] = "PREFLIGHT"

        # Snapshot frame info so the Response tab can display it after submission
        _sub["frame_spec"]       = getattr(scene, "rf_frame_spec",        "") or getattr(scene, "rf_frame_range", "")
        _sub["frame_count"]      = getattr(scene, "rf_frame_count",       "")
        _sub["task_count"]       = getattr(scene, "rf_task_count",        "")
        _sub["scout_task_count"] = getattr(scene, "rf_scout_task_count",  "")
        # Snapshot Blender version string for the Response tab job line
        bv = getattr(scene, "rf_blender_version", "").strip()
        if not bv:
            _v = bpy.app.version
            bv = f"{_v[0]}.{_v[1]}.{_v[2]}"
        if not bv.lower().startswith("blender"):
            bv = f"Blender {bv}"
        _sub["blender_ver_str"] = bv

        # ── Open standalone OS window (tkinter) ─────────────────────────────
        if _TK_AVAILABLE:
            vi = {
                "is_dirty":  bpy.data.is_dirty,
                "no_camera": not scene.camera and not getattr(scene, "rf_camera", "").strip(),
                "gcp_mode":  _sub.get("gcp_mode", False),
                "deps":      _sub.get("deps", []),
                "missing":   _sub.get("missing", []),
            }
            win = SubmissionWindow(vi)
            win.open()
            return {"FINISHED"}

        # Fallback: Blender native dialog when tkinter is unavailable
        try:
            return context.window_manager.invoke_props_dialog(
                self, width=700, confirm_text="Close")
        except TypeError:
            return context.window_manager.invoke_props_dialog(self, width=700)

    def draw(self, context):
        layout = self.layout
        state  = _sub["state"]

        # Auto-advance tab to match submission state
        if state == "SUBMITTING":
            self.active_tab = "progress"
        elif state in ("COMPLETE", "ERROR"):
            self.active_tab = "response"

        # ── 3-tab bar ─────────────────────────────────────────────────────────
        row = layout.row()
        row.prop_tabs_enum(self, "active_tab")
        layout.separator(factor=0.5)

        # ── Tab content ───────────────────────────────────────────────────────
        if self.active_tab == "validation":
            _draw_validation(layout)
        elif self.active_tab == "progress":
            _draw_submitting(layout)
        elif self.active_tab == "response":
            if state == "ERROR":
                _draw_error(layout)
            elif state == "COMPLETE":
                _draw_complete(layout)
            else:
                col = layout.column(align=True)
                col.scale_y = 1.2
                col.label(text="Waiting for submission to complete…", icon="RENDER_ANIMATION")
                col.label(text="Switch to the Progress tab to monitor.", icon="INFO")

    def execute(self, context):
        # Called when user clicks the built-in "Close" button
        return {"FINISHED"}

    def check(self, context):
        # Always return True so tab switches and state changes both trigger a redraw
        return True


class RF_OT_StartSubmission(Operator):
    """Transition from PREFLIGHT to SUBMITTING; start the background thread."""
    bl_idname = "rf.start_submission"
    bl_label  = "Start Submission"

    def execute(self, context):
        token      = _get_token()
        blend_path = bpy.context.blend_data.filepath

        if not token or not blend_path:
            self.report({"ERROR"}, "Missing token or blend path.")
            return {"CANCELLED"}

        # Re-scan after Save As, on Blender's main thread, for either provider.
        current = _scan_deps()
        missing = [d for d in current if not d["exists"]]
        with _sub_lock:
            _sub["deps"] = current
            _sub["missing"] = missing
        if missing:
            message = "Missing dependency: " + missing[0]["rel_path"]
            _sub["state"] = "ERROR"
            _sub["error"] = message
            self.report({"ERROR"}, message)
            return {"CANCELLED"}

        # Capture scene-level properties NOW before the thread starts
        payload     = _build_payload(context)
        scene_props = dict(payload)
        provider    = scene_props.get("provider", "renderfarm")

        with _sub_lock:
            _sub["state"]    = "SUBMITTING"
            _sub["cancel"]   = False
            _sub["gcp_mode"] = (provider == "gcp")

        # Branch: GCP uses a direct GCS upload path; renderfarm uses the full asset pipeline
        if provider == "gcp":
            run_fn   = _run_gcp_submission
            run_args = (scene_props, token, blend_path, payload)
        else:
            run_fn   = _run_submission
            run_args = (scene_props, token, blend_path, payload)

        # Start background thread
        t = threading.Thread(
            target=run_fn,
            args=run_args,
            daemon=True,
        )
        t.start()

        # Register tick timer — keeps dialog alive and redraws
        def _tick():
            _redraw()
            return 0.15 if _sub["state"] == "SUBMITTING" else None

        bpy.app.timers.register(_tick, first_interval=0.15)

        return {"FINISHED"}


class RF_OT_CancelSubmission(Operator):
    """Set the cancel flag so the background thread stops gracefully."""
    bl_idname = "rf.cancel_submission"
    bl_label  = "Cancel"

    def execute(self, context):
        with _sub_lock:
            _sub["cancel"] = True
        return {"FINISHED"}


class RF_OT_OpenDashboard(Operator):
    """Open the submitted job page in a browser."""
    bl_idname = "rf.open_dashboard"
    bl_label  = "Open Dashboard"

    def execute(self, context):
        job_number = _sub.get("job_number", "")
        if job_number:
            try:
                padded = str(int(job_number)).zfill(5)
            except (ValueError, TypeError):
                padded = str(job_number)
            url = f"{WEB_BASE}/jobs/{padded}"
        else:
            url = WEB_BASE
        try:
            bpy.ops.wm.url_open(url=url)
        except Exception:
            webbrowser.open(url)
        return {"FINISHED"}


# ── Kept for backward compat ──────────────────────────────────────────────────
class RF_OT_SubmitClose(Operator):
    """No-op kept for compatibility."""
    bl_idname = "rf.submit_close"
    bl_label  = "Close"

    def execute(self, context):
        return {"FINISHED"}


class RF_OT_SaveAndContinue(Operator):
    """Save the .blend file then start uploading."""
    bl_idname = "rf.save_and_continue"
    bl_label  = "Save Scene and Continue Submission"

    def execute(self, context):
        bpy.ops.wm.save_mainfile()
        bpy.ops.rf.start_submission()
        return {"FINISHED"}


class RF_OT_ContinueSubmit(Operator):
    """Start uploading without saving (kept for compat)."""
    bl_idname = "rf.continue_submit"
    bl_label  = "Continue Submission"

    def execute(self, context):
        bpy.ops.rf.start_submission()
        return {"FINISHED"}


# ── Environment / asset management operators ──────────────────────────────────
class RF_OT_AddEnvVar(Operator):
    bl_idname = "rf.add_env_var";    bl_label = "Add Extra Environment Variable"
    def execute(self, context):
        context.scene.rf_env_vars.variables.add(); return {"FINISHED"}

class RF_OT_RemoveEnvVar(Operator):
    bl_idname = "rf.remove_env_var"; bl_label = "Remove Variable"
    index: bpy.props.IntProperty()
    def execute(self, context):
        context.scene.rf_env_vars.variables.remove(self.index); return {"FINISHED"}

class RF_OT_AddFileAsset(Operator):
    bl_idname = "rf.add_file_asset"; bl_label = "Add Extra File Asset"
    filepath: StringProperty(subtype="FILE_PATH")
    def invoke(self, context, event):
        context.window_manager.fileselect_add(self); return {"RUNNING_MODAL"}
    def execute(self, context):
        if self.filepath:
            context.scene.rf_extra_files.add().file_path = self.filepath
        return {"FINISHED"}

class RF_OT_RemoveFileAsset(Operator):
    bl_idname = "rf.remove_file_asset"; bl_label = "Remove"
    index: bpy.props.IntProperty()
    def execute(self, context):
        context.scene.rf_extra_files.remove(self.index); return {"FINISHED"}

class RF_OT_AddDirAsset(Operator):
    bl_idname = "rf.add_dir_asset"; bl_label = "Add Extra Directory Asset"
    filepath: StringProperty(subtype="DIR_PATH")
    def invoke(self, context, event):
        self.filepath = ""; context.window_manager.fileselect_add(self); return {"RUNNING_MODAL"}
    def execute(self, context):
        if self.filepath:
            context.scene.rf_extra_dirs.add().dir_path = self.filepath
        return {"FINISHED"}

class RF_OT_RemoveDirAsset(Operator):
    bl_idname = "rf.remove_dir_asset"; bl_label = "Remove"
    index: bpy.props.IntProperty()
    def execute(self, context):
        context.scene.rf_extra_dirs.remove(self.index); return {"FINISHED"}


# ──────────────────────────────────────────────────────────────────────────────
# Panels
# ──────────────────────────────────────────────────────────────────────────────
class _Base(Panel):
    bl_space_type  = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context     = "render"
    def draw(self, context): pass

class RF_PT_Root(_Base):
    bl_label  = "Renderfarm Render Submitter"
    bl_idname = "RF_PT_root"

class RF_OT_Dependencies(Operator):
    """Review detected paths and missing files locally without uploading"""
    bl_idname = "rf.dependencies"
    bl_label = "Blender Dependency Manager"

    search: StringProperty(name="Filter", options={'SKIP_SAVE'})
    missing_only: bpy.props.BoolProperty(name="Missing only", options={'SKIP_SAVE'})
    page: bpy.props.IntProperty(name="Page", default=1, min=1, options={'SKIP_SAVE'})

    def invoke(self, context, event):
        self.files = sorted(_scan_deps(), key=lambda d: (d["exists"], d["type"], d["rel_path"]))
        return context.window_manager.invoke_props_dialog(self, width=680)

    def draw(self, context):
        layout = self.layout
        missing = sum(not d["exists"] for d in self.files)
        size = _fmt_size(sum(d["size"] for d in self.files))
        layout.label(text=f"{len(self.files)} files   •   {size}   •   {missing} missing",
                     icon="ERROR" if missing else "CHECKMARK")
        row = layout.row(align=True)
        row.prop(self, "search", icon="VIEWZOOM")
        row.prop(self, "missing_only")
        matches = [d for d in self.files if (not self.missing_only or not d["exists"])
                   and self.search.casefold() in " ".join((d["type"], d["rel_path"], d["referenced_by"])).casefold()]
        pages = max(1, (len(matches) + 7) // 8)
        start = (min(self.page, pages) - 1) * 8
        for dep in matches[start:start + 8]:
            box = layout.box()
            box.alert = not dep["exists"]
            box.label(text=dep["rel_path"], icon="FILE" if dep["exists"] else "ERROR")
            detail = _fmt_size(dep["size"]) if dep["exists"] else "Missing"
            box.label(text=f'{_type_group(dep["type"])}   •   {dep["referenced_by"]}   •   {detail}')
        row = layout.row()
        row.label(text=f"{len(matches)} matches   •   Page {min(self.page, pages)} of {pages}")
        row.prop(self, "page")
        layout.label(text="Close and reopen to rescan. Submission checks these paths again.")

    def execute(self, context):
        return {"FINISHED"}


class RF_PT_Job(_Base):
    bl_label     = "Renderfarm Job"
    bl_idname    = "RF_PT_job"
    bl_parent_id = "RF_PT_root"

    def draw(self, context):
        layout = self.layout
        scene  = context.scene
        email  = _get_email()

        box = layout.box()
        row = box.row()
        if email:
            row.label(text=email, icon="CHECKMARK")
            row.operator("rf.disconnect", text="Disconnect", icon="PANEL_CLOSE")
        else:
            row.label(text="Not connected", icon="UNLINKED")

        layout.operator("rf.connect",        text="Connect",        icon="LINKED")
        layout.operator("rf.preview_script", text="Preview Script", icon="TEXT")
        layout.operator("rf.dependencies", text="Dependency Manager", icon="FILE_FOLDER")

        # ── Provider selector ─────────────────────────────────────────────
        layout.separator()
        row = layout.row(align=True)
        row.label(text="Provider:")
        row.prop(scene, "rf_provider", text="")
        layout.separator()

        # ── Notifications section ─────────────────────────────────────────────
        notif_box = layout.box()
        notif_row = notif_box.row()
        notif_row.prop(scene, "rf_show_notifications",
                       icon="TRIA_DOWN" if scene.rf_show_notifications else "TRIA_RIGHT",
                       emboss=False, text="")
        notif_row.label(text="Notifications", icon="WORLD")
        if scene.rf_show_notifications:
            notif_box.prop(scene, "rf_notify_email",
                           text="Email when job completes")
            if scene.rf_notify_email:
                em = _get_user_email()
                if em:
                    notif_box.label(text=em, icon="MAIL")
            notif_box.prop(scene, "rf_notify_sound",
                           text="Sound notification on this device")
            if scene.rf_notify_sound:
                notif_box.operator("rf.preview_sound",
                                   text="Preview Sound", icon="PLAY")
            notif_box.separator(factor=0.4)
            notif_box.label(text="Notify on:")
            row = notif_box.row()
            row.prop(scene, "rf_notify_on", expand=True)

        layout.separator(factor=0.5)

        # ── Project guard — block submission when no active project exists ───
        has_project = scene.rf_project not in ("none", "", None)
        if not has_project:
            box = layout.box()
            box.alert = True
            box.label(text="No active project selected.", icon="ERROR")
            box.label(text="Go to Admin → Projects and create one first.")
        else:
            submit_label = "Submit to GCP" if scene.rf_provider == "gcp" else "Submit"
            layout.operator("rf.submit", text=submit_label, icon="RENDER_STILL")

        if scene.rf_status_msg:
            row  = layout.row()
            icon = ("CHECKMARK" if scene.rf_status_type == "OK"
                    else "ERROR" if scene.rf_status_type == "ERROR" else "INFO")
            row.label(text=scene.rf_status_msg, icon=icon)

class RF_PT_Configuration(_Base):
    bl_label = "Configuration"; bl_idname = "RF_PT_configuration"; bl_parent_id = "RF_PT_root"

class RF_PT_General(_Base):
    bl_label = "General"; bl_idname = "RF_PT_general"; bl_parent_id = "RF_PT_configuration"

    def draw(self, context):
        layout = self.layout; scene = context.scene
        layout.label(text="Job Title:");      layout.prop(scene, "rf_job_title",        text="")
        layout.label(text="Project:");        layout.prop(scene, "rf_project",           text="")
        layout.label(text="Instance Type:");  layout.prop(scene, "rf_instance_type",     text="")
        layout.label(text="Machine Type:");   layout.prop(scene, "rf_machine_type",      text="")
        layout.prop(scene, "rf_preemptible", text="Preemptible")
        if scene.rf_preemptible:
            layout.label(text="Preemptible Retries:"); layout.prop(scene, "rf_preemptible_retries", text="")
        layout.label(text="Blender Version:"); layout.prop(scene, "rf_blender_version",  text="")
        layout.label(text="Render Software:"); layout.prop(scene, "rf_render_software",  text="")

class RF_PT_RenderSettings(_Base):
    bl_label = "Render Settings"; bl_idname = "RF_PT_render_settings"; bl_parent_id = "RF_PT_configuration"

    def draw(self, context):
        layout = self.layout; scene = context.scene
        layout.row(align=True).prop(scene, "rf_resolution_x",   text="Resolution X")
        layout.row(align=True).prop(scene, "rf_resolution_y",   text="Resolution Y")
        layout.row(align=True).prop(scene, "rf_resolution_pct", text="Resolution %")
        layout.label(text="Camera:"); layout.prop(scene, "rf_camera_override", text="")
        layout.row(align=True).prop(scene, "rf_samples", text="Samples")

class RF_PT_Frames(_Base):
    bl_label = "Frames"; bl_idname = "RF_PT_frames"; bl_parent_id = "RF_PT_configuration"

    def draw(self, context):
        layout = self.layout; scene = context.scene
        layout.row(align=True).prop(scene, "rf_chunk_size", text="Chunk Size")
        layout.prop(scene, "rf_use_custom_range", text="Use Custom Range")
        if scene.rf_use_custom_range:
            layout.row(align=True).prop(scene, "rf_frame_range", text="Custom Range")
        layout.prop(scene, "rf_use_scout_frames", text="Use Scout Frames")
        if scene.rf_use_scout_frames:
            layout.row(align=True).prop(scene, "rf_scout_frames", text="Scout Frames")

        # ── Tiles (Mosaic Rendering) ───────────────────────────────────────────
        layout.separator()
        layout.prop(scene, "rf_use_tiles", text="Tiled (Mosaic) Rendering")
        if scene.rf_use_tiles:
            layout.row(align=True).prop(scene, "rf_tiles", text="Tiles")
            # Inline grid hint: "9 tiles (3×3 grid)"
            try:
                import math
                tp = scene.rf_tiles.replace(" ", "").split("-")
                ts = int(tp[0]); te = int(tp[-1]) if len(tp) > 1 else ts
                tc = max(1, te - ts + 1)
                sq = int(math.isqrt(tc))
                hint = f"{tc} tiles ({sq}×{sq} grid)" if sq * sq == tc else f"{tc} tiles"
                layout.label(text=hint, icon="MESH_GRID")
            except Exception:
                pass

class RF_PT_FrameInfo(_Base):
    bl_label = "Frame Info"; bl_idname = "RF_PT_frame_info"
    bl_parent_id = "RF_PT_configuration"; bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout; scene = context.scene
        fields = [
            ("rf_frame_spec",        "Frame Spec"),
            ("rf_frame_count",       "Frame Count"),
            ("rf_task_count",        "Task Count"),
        ]
        if scene.rf_use_scout_frames:
            fields += [
                ("rf_scout_spec",        "Scout Spec"),
                ("rf_scout_frame_count", "Scout Frame Count"),
                ("rf_scout_task_count",  "Scout Task Count"),
            ]
        for prop, label in fields:
            row = layout.row(align=True); row.active = False; row.prop(scene, prop, text=label)

class RF_PT_Addons(_Base):
    bl_label = "Add-ons"; bl_idname = "RF_PT_addons"; bl_parent_id = "RF_PT_root"

    def draw(self, context):
        layout = self.layout; scene = context.scene
        if scene.rf_addon_props:
            for addon in scene.rf_addon_props:
                row = layout.row()
                row.prop(addon, "enabled", text=addon.name)
                row.prop(addon, "menu_option", text="")
        else:
            layout.label(text="Click Connect to load compatible add-ons.", icon="INFO")

class RF_PT_Advanced(_Base):
    bl_label = "Advanced"; bl_idname = "RF_PT_advanced"; bl_parent_id = "RF_PT_root"

    def draw(self, context):
        self.layout.prop(context.scene, "rf_output_folder", text="Output Folder")

class RF_PT_ExtraFiles(_Base):
    bl_label = "Extra File Assets"; bl_idname = "RF_PT_extra_files"; bl_parent_id = "RF_PT_advanced"

    def draw(self, context):
        layout = self.layout; scene = context.scene
        layout.operator("rf.add_file_asset", text="Add Extra File Asset")
        for i, item in enumerate(scene.rf_extra_files):
            row = layout.row(align=True); row.prop(item, "file_path", text="")
            row.operator("rf.remove_file_asset", text="", icon="X").index = i

class RF_PT_ExtraDirs(_Base):
    bl_label = "Extra Directory Assets"; bl_idname = "RF_PT_extra_dirs"; bl_parent_id = "RF_PT_advanced"

    def draw(self, context):
        layout = self.layout; scene = context.scene
        layout.operator("rf.add_dir_asset", text="Add Extra Directory Asset")
        for i, item in enumerate(scene.rf_extra_dirs):
            row = layout.row(align=True); row.prop(item, "dir_path", text="")
            row.operator("rf.remove_dir_asset", text="", icon="X").index = i

class RF_PT_ExtraEnv(_Base):
    bl_label = "Extra Environment"; bl_idname = "RF_PT_extra_env"; bl_parent_id = "RF_PT_advanced"

    def draw(self, context):
        layout = self.layout; scene = context.scene
        layout.operator("rf.add_env_var", text="Add Extra Environment Variable")
        for i, var in enumerate(scene.rf_env_vars.variables):
            row = layout.row()
            row.prop(var, "variable_name",  text="Variable")
            row.prop(var, "variable_value", text="Value")
            row.operator("rf.remove_env_var", text="", icon="X").index = i

class RF_PT_AdditionalOptions(_Base):
    bl_label = "Additional Rendering Options"; bl_idname = "RF_PT_additional_options"; bl_parent_id = "RF_PT_advanced"

    def draw(self, context):
        layout = self.layout; scene = context.scene
        layout.prop(scene, "rf_disable_audio",           text="Disable Audio")
        layout.prop(scene, "rf_update_camera_per_frame", text="Update active camera every frame")
        layout.prop(scene, "rf_render_all_view_layers",  text="Render all active view layers")


# ──────────────────────────────────────────────────────────────────────────────
# Registration
# ──────────────────────────────────────────────────────────────────────────────
CLASSES = [
    RFExtraFileAsset, RFExtraDirAsset, RFEnvVar, RFEnvVarList, RFAddonProp,
    RFPreferences,
    RF_OT_Connect, RF_OT_Disconnect, RF_OT_PreviewScript, RF_OT_PreviewSound,
    RF_OT_Dependencies, RF_OT_Submit, RF_OT_StartSubmission, RF_OT_CancelSubmission,
    RF_OT_SubmitClose, RF_OT_SaveAndContinue, RF_OT_ContinueSubmit,
    RF_OT_OpenDashboard,
    RF_OT_AddEnvVar, RF_OT_RemoveEnvVar,
    RF_OT_AddFileAsset, RF_OT_RemoveFileAsset,
    RF_OT_AddDirAsset,  RF_OT_RemoveDirAsset,
    RF_PT_Root, RF_PT_Job, RF_PT_Configuration,
    RF_PT_General, RF_PT_RenderSettings, RF_PT_Frames, RF_PT_FrameInfo,
    RF_PT_Addons, RF_PT_Advanced,
    RF_PT_ExtraFiles, RF_PT_ExtraDirs, RF_PT_ExtraEnv, RF_PT_AdditionalOptions,
]

def register():
    for cls in CLASSES:
        register_class(cls)

    S = bpy.types.Scene
    S.rf_job_title             = bpy.props.StringProperty(name="Job Title", default="Blender Linux Render")
    S.rf_provider              = bpy.props.EnumProperty(
        name="Provider",
        description="Cloud backend to submit this job to",
        items=[
            ("renderfarm", "Renderfarm", "Submit to the Renderfarm cloud backend"),
            ("gcp",        "GCP",        "Submit to Google Cloud Platform rendering"),
        ],
        default="renderfarm",
    )
    S.rf_project               = bpy.props.EnumProperty(name="Project", items=[("none","— click Connect —","")])
    S.rf_instance_type         = bpy.props.EnumProperty(name="Instance Type", items=[("GPU","GPU",""),("CPU","CPU","")], update=_update_instance_type)
    S.rf_machine_type          = bpy.props.EnumProperty(name="Machine Type", items=_FALLBACK_MACHINE_TYPES["GPU"])
    S.rf_preemptible           = bpy.props.BoolProperty(name="Preemptible", default=True)
    S.rf_preemptible_retries   = bpy.props.IntProperty(name="Preempted Retries", default=1, min=1, max=100)
    S.rf_blender_version       = bpy.props.EnumProperty(name="Blender Version", items=BLENDER_VERSIONS,
        default="blender-5-2" if bpy.app.version[:2] == (5, 2) else "blender-4-2-lts")
    S.rf_render_software       = bpy.props.EnumProperty(name="Render Software", items=[("Cycles","Cycles",""),("Eevee","Eevee","")])
    S.rf_resolution_x          = bpy.props.IntProperty(name="Resolution X", min=1, max=16384)
    S.rf_resolution_y          = bpy.props.IntProperty(name="Resolution Y", min=1, max=16384)
    S.rf_resolution_pct        = bpy.props.IntProperty(name="Resolution %", min=1, max=1000)
    S.rf_camera_override       = bpy.props.EnumProperty(name="Camera", items=[("none","None","")])
    S.rf_samples               = bpy.props.IntProperty(name="Samples", min=1, max=10000)
    S.rf_chunk_size            = bpy.props.IntProperty(name="Chunk Size", default=1, min=1, max=800, update=_on_chunk_updated)
    S.rf_use_custom_range      = bpy.props.BoolProperty(name="Use Custom Range", default=True)
    S.rf_frame_range           = bpy.props.StringProperty(name="Custom Range", default="1-100", update=_on_range_updated)
    S.rf_use_scout_frames      = bpy.props.BoolProperty(name="Use Scout Frames", default=True, update=_on_scout_updated)
    S.rf_scout_frames          = bpy.props.StringProperty(name="Scout Frames", default="fml:3", update=_on_scout_updated)
    S.rf_use_tiles             = bpy.props.BoolProperty(
        name="Tiled Rendering",
        description="Split each frame across multiple cloud machines (mosaic rendering). Enter a range like 1-9 for a 3×3 grid.",
        default=False,
        update=_on_tiles_updated,
    )
    S.rf_tiles                 = bpy.props.StringProperty(
        name="Tiles",
        description="Tile range e.g. 1-9 for a 3×3 grid, 1-16 for 4×4. Each tile renders on its own cloud machine.",
        default="1-9",
        update=_on_tiles_updated,
    )
    S.rf_frame_spec            = bpy.props.StringProperty(name="Frame Spec",        default="")
    S.rf_scout_spec            = bpy.props.StringProperty(name="Scout Spec",        default="")
    S.rf_frame_count           = bpy.props.StringProperty(name="Frame Count",       default="")
    S.rf_task_count            = bpy.props.StringProperty(name="Task Count",        default="")
    S.rf_scout_frame_count     = bpy.props.StringProperty(name="Scout Frame Count", default="")
    S.rf_scout_task_count      = bpy.props.StringProperty(name="Scout Task Count",  default="")
    S.rf_output_folder         = bpy.props.StringProperty(name="Output Folder", default="", subtype="DIR_PATH")
    S.rf_disable_audio         = bpy.props.BoolProperty(name="Disable Audio", default=True)
    S.rf_update_camera_per_frame = bpy.props.BoolProperty(name="Update active camera every frame", default=False)
    S.rf_render_all_view_layers  = bpy.props.BoolProperty(name="Render all active view layers", default=False)
    S.rf_status_msg            = bpy.props.StringProperty(default="")
    S.rf_status_type           = bpy.props.StringProperty(default="INFO")
    S.rf_extra_files           = CollectionProperty(type=RFExtraFileAsset)
    S.rf_extra_dirs            = CollectionProperty(type=RFExtraDirAsset)
    S.rf_env_vars              = bpy.props.PointerProperty(type=RFEnvVarList)
    S.rf_addon_props           = CollectionProperty(type=RFAddonProp)

    # Notification preferences
    S.rf_show_notifications = bpy.props.BoolProperty(name="Show Notifications", default=False)
    S.rf_notify_email       = bpy.props.BoolProperty(
        name="Email notification when job completes",
        description="Send an email to your account when this job finishes",
        default=True,
    )
    S.rf_notify_sound       = bpy.props.BoolProperty(
        name="Sound notification on this device",
        description="Play a sound on this computer when the job finishes",
        default=True,
    )
    S.rf_notify_on          = bpy.props.EnumProperty(
        name="Notify on",
        items=[
            ("SUCCESS", "Success only",          ""),
            ("BOTH",    "Success and failure",   ""),
            ("FAILURE", "Failure only",          ""),
        ],
        default="BOTH",
    )

    # Generate sound files on install
    try:
        _ensure_sounds()
    except Exception as _e:
        print(f"[Renderfarm] Could not generate sounds: {_e}")

    # Auto-restore saved session
    token, email = _load_token()
    if token and email:
        def _restore():
            try:
                prefs = bpy.context.preferences.addons[__name__].preferences
                prefs.access_token = token
                prefs.user_email   = email
            except Exception:
                pass
        bpy.app.timers.register(_restore, first_interval=0.5)


def unregister():
    _stop_auth_server()
    props = [
        "rf_job_title","rf_project","rf_instance_type","rf_machine_type",
        "rf_preemptible","rf_preemptible_retries","rf_blender_version","rf_render_software",
        "rf_resolution_x","rf_resolution_y","rf_resolution_pct","rf_camera_override","rf_samples",
        "rf_chunk_size","rf_use_custom_range","rf_frame_range","rf_use_scout_frames","rf_scout_frames",
        "rf_frame_spec","rf_scout_spec","rf_frame_count","rf_task_count",
        "rf_scout_frame_count","rf_scout_task_count","rf_output_folder","rf_disable_audio",
        "rf_update_camera_per_frame","rf_render_all_view_layers","rf_status_msg","rf_status_type",
        "rf_extra_files","rf_extra_dirs","rf_env_vars","rf_addon_props",
        "rf_use_tiles","rf_tiles","rf_provider",
        "rf_show_notifications","rf_notify_email","rf_notify_sound","rf_notify_on",
    ]
    for p in props:
        if hasattr(bpy.types.Scene, p): delattr(bpy.types.Scene, p)
    for cls in reversed(CLASSES):
        unregister_class(cls)


if __name__ == "__main__":
    register()
