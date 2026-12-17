"""Run Blender in background with --factory-startup --python-exit-code 1 --python tests/blender_dependencies.py -- PATH_TO_PROBE."""
import sys
import tempfile
from pathlib import Path

import bpy

repo = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(repo / "blender-addon"), str(repo / "worker")]
import renderfarm_submitter as rf
import renderfarm_worker as worker

root = Path(sys.argv[sys.argv.index("--") + 1]).resolve()
rf.register()
rf._maybe_start_poller = lambda *args: None
rf._upload_blend_to_gcs = lambda *args, **kwargs: "test/scene.blend"
rf._upload_asset = lambda path, *args, **kwargs: Path(path).as_uri()

for name in ("simple", "linked"):
    scene = root / (name + ".blend")
    bpy.ops.wm.open_mainfile(filepath=str(scene))
    files = rf._scan_deps()
    expected = {scene.name}
    if name == "linked":
        expected.update(["assets/prop.blend", "assets/set.blend", "assets/maps/check.png"])
        expected.update(f"blendcache_linked/466162726963_{n:06d}_00.bphys" for n in range(1, 13))
    assert all(d["exists"] for d in files)
    assert sorted(d["rel_path"] for d in files) == sorted(expected)
    sent = []

    def post(endpoint, data, token):
        if endpoint == "/jobs/preflight":
            return {"missing": [a["sha256"] for a in data["assets"]]}
        assert endpoint == "/jobs"
        sent.append(data["manifest"])
        return {"id": "1", "jobNumber": "test"}

    rf._post = post
    rf._sub.update(deps=files, cancel=False)
    rf._run_gcp_submission({"frames": "1-12"}, "test", str(scene), {})
    assert rf._sub["state"] == "COMPLETE", rf._sub.get("error")
    assert sent[0]["layout"] == "blender-tree-v1"
    assert sent[0]["scene_path"] == scene.name
    assert {a["path"] for a in sent[0]["assets"]} == expected - {scene.name}
    finalized = []
    rf._patch = lambda endpoint, data, token: finalized.append(data["manifest"])
    rf._run_submission({"frames": "1-12"}, "test", str(scene), {})
    assert rf._sub["state"] == "COMPLETE", rf._sub.get("error")
    assert finalized[0]["layout"] == "blender-tree-v1"
    assert {a["path"] for a in finalized[0]["assets"]} == expected
    with tempfile.TemporaryDirectory() as folder:
        restored = worker.prepare_scene_v7({"manifest": finalized[0]}, folder)
        assert Path(restored) == Path(folder).resolve() / scene.name
        assert {p.relative_to(folder).as_posix() for p in Path(folder).rglob("*") if p.is_file()} == expected
        if name == "linked":
            bpy.ops.wm.open_mainfile(filepath=restored)
            assert bpy.data.objects["Fabric"].modifiers[0].point_cache.is_baked
            for rel in ["assets/maps/check.png", "blendcache_linked/466162726963_000006_00.bphys"]:
                path = Path(folder) / rel
                path.unlink()
                assert rel in {d["rel_path"] for d in rf._scan_deps() if not d["exists"]}
            bpy.ops.wm.open_mainfile(filepath=str(scene))
    print("PASS", name, len(files), "files, simulated GCP and local submission, local worker")

rf.unregister()
