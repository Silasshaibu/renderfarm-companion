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
        job = dict(id=1, jobNumber='RF-test', manifest=dict(
            layout='blender-tree-v1', scene_path='test.blend', assets=[asset]))

        def api(method, path, token, body):
            self.assertEqual((method, path, token), ('POST', '/workers', 'paired'))
            events.append((body['action'], body['active']))
            return {'job': job if body['action'] == 'claim' else None}

        def render(item, engines, token):
            stop.set()
            self.assertEqual(item, job)
            self.assertEqual(engines, {'blender': 'blender'})

        with tempfile.TemporaryDirectory() as directory:
            session = Path(directory)/'session.json'
            session.write_text(json.dumps({'token':'paired'}))
            with patch.object(automatic, 'SESSION', session), patch.object(
                    worker, 'find_blender', return_value='blender'), patch.object(
                    automatic.subprocess, 'check_output', return_value='Blender 5.2.2'), patch.object(
                    worker, 'detect_gpu', return_value={'available':True}), patch.object(
                    worker, '_api', side_effect=api), patch.object(
                    worker, 'render_job', side_effect=render) as renderer:
                automatic.run(stop)
                renderer.assert_called_once()
        self.assertEqual(events[0], ('claim', None))
        self.assertEqual(events[-1], ('heartbeat', None))

    def test_invalid_download_rejected(self):
        for url in ['file:///private', 'https://example.com/scene.blend']:
            with self.assertRaises(ValueError):
                automatic.check_assets(dict(layout='blender-tree-v1', scene_path='test.blend',
                    assets=[dict(path='test.blend', blob_url=url, sha256='0'*64)]))


if __name__ == '__main__':
    unittest.main()
