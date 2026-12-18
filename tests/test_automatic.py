import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'worker'))
import automatic
from automatic import worker


class Pickup(unittest.TestCase):
    def test_registration_claim_and_drain(self):
        stop = threading.Event()
        events = []
        asset = dict(path='test.blend', sha256='5'*64,
                     blob_url='https://test.public.blob.vercel-storage.com/test.blend')
        job = dict(id=1, frame=12, attempt=1, threads=2, lease="abc", jobNumber='RF-test', manifest=dict(
            layout='blender-tree-v1', scene_path='test.blend', assets=[asset]))

        def api(method, path, token, body):
            self.assertEqual((method, path, token), ('POST', '/workers', 'paired'))
            events.append((body['action'], body.get('active')))
            return {'protocol':2, 'accepted':True, 'job': job if body['action'] == 'claim' else None}

        def render(item, blender, token, lost):
            stop.set()
            self.assertEqual(item, job)
            self.assertEqual(blender, 'blender')
            return 'https://test.public.blob.vercel-storage.com/frame.png'

        with tempfile.TemporaryDirectory() as directory:
            session = Path(directory)/'session.json'
            session.write_text(json.dumps({'token':'paired'}))
            with patch.object(automatic, 'SESSION', session), patch.object(
                    worker, 'find_blender', return_value='blender'), patch.object(
                    automatic.subprocess, 'check_output', return_value='Blender 5.2.2'), patch.object(
                    worker, 'detect_gpu', return_value={'available':True}), patch.object(
                    worker, '_api', side_effect=api), patch.object(
                    automatic, 'render_frame', side_effect=render) as renderer:
                automatic.run(stop)
                renderer.assert_called_once()
        self.assertEqual(events[:2], [('register', None), ('claim', None)])
        self.assertEqual(events[-1], ('heartbeat', None))

    def test_invalid_download_rejected(self):
        for url in ['file:///private', 'https://example.com/scene.blend']:
            with self.assertRaises(ValueError):
                automatic.check_assets(dict(layout='blender-tree-v1', scene_path='test.blend',
                    assets=[dict(path='test.blend', blob_url=url, sha256='0'*64)]))

    def test_render_timeout_kills_process_without_upload(self):
        job = dict(manifest={"instance_type":"CPU"}, frame=1, threads=1, minutes=1, allowGpu=False)
        with patch.object(automatic, "check_assets"), patch.object(
                worker, "prepare_scene_v7", return_value="sample.blend"), patch.object(
                automatic.subprocess, "Popen") as launch, patch.object(
                worker, "upload_frame") as upload, patch("time.monotonic", side_effect=[0,61]):
            proc = launch.return_value.__enter__.return_value
            proc.poll.return_value = None
            with self.assertRaises(TimeoutError):
                automatic.render_frame(job, "blender", "test", threading.Event())
            proc.kill.assert_called_once()
            upload.assert_not_called()
            command = launch.call_args.args[0]
            self.assertEqual(command[command.index("--threads")+1], "1")
            self.assertIn("--disable-autoexec", command)


if __name__ == '__main__':
    unittest.main()
