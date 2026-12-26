"""Provider tests, run inside the tool's own isolated environment.

    .cw/envs/opencv/bin/python -I providers/opencv/tests/test_adapter.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(os.path.dirname(HERE), "src", "adapter.py")
FIXTURES = os.path.join(HERE, "..", "..", "..", "conformance", "fixtures")
sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402

SIZE = (1000, 1000)


def ask(path, **settings):
    with tempfile.TemporaryDirectory() as out:
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": "video.analyze.track-faces@1", "inputs": {"video": {"path": path}},
            "settings": settings, "output_dir": out}}
        reply = json.loads(subprocess.run([sys.executable, "-I", ADAPTER], input=json.dumps(request) + "\n",
                                          capture_output=True, text=True, check=True).stdout)
        if "error" in reply:
            return reply["error"]["data"]
        with open(reply["result"]["outputs"]["faces"]["path"], encoding="utf-8") as f:
            return json.load(f)


class Blocking(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = tmp.name

    def preview(self, plan, **settings):
        path = os.path.join(self.out, "plan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(plan, f)
        settings = {"fps": 24, "portrait": False, "vertical_fov": 42, **settings}
        params = {"capability": "video.generate.blocking@1", "inputs": {"plan": {"path": path}},
                  "settings": settings, "output_dir": self.out}
        request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": params})
        return json.loads(subprocess.run([sys.executable, "-I", ADAPTER], input=request + "\n",
                                         text=True, capture_output=True, check=True).stdout)

    def test_decoded_portrait_crossing(self):
        import cv2
        import numpy as np
        result = self.preview({"duration": 1, "actors": [[[-0.5, 0, 0], [0.5, 0, 0]]]}, fps=10, portrait=True)
        video = result["result"]["outputs"]["video"]
        self.assertEqual(video["props"]["duration"], 1)
        capture = cv2.VideoCapture(video["path"])
        try:
            self.assertEqual(capture.get(cv2.CAP_PROP_FPS), 10)
            centres = []
            while True:
                ok, frame = capture.read()
                if not ok:
                    break
                self.assertEqual(frame.shape[:2], (640, 360))
                centres.append(np.where(frame[:, :, 2] > 200)[1].mean())
            self.assertEqual(len(centres), 10)
            self.assertLess(centres[0], 150)
            self.assertGreater(centres[-1], 210)
        finally:
            capture.release()

    def test_tilt_keeps_feet_on_target(self):
        import blocking
        import numpy as np
        camera = np.array([[0, 1, 6], [0, 6, 2]])
        origin = np.zeros((2, 3))
        for t in (0, 0.5, 1):
            with self.subTest(t=t):
                frame = blocking.frame((640, 360), 469, camera, origin, [origin], t)
                # The camera aims at the feet, so they stay at the frame centre.
                self.assertEqual(np.flatnonzero(frame[:, 320, 2] > 200)[-1], 180)

    def test_bad_camera_never_publishes_a_partial_clip(self):
        for fps in (9, 24):
            for move in ({"camera": [[0, 1, 2], [0, 1, -2]]},
                         {"camera": [[0, 6, 0]] * 2, "target": [[-1, 0, 0], [2, 0, 0]]}):
                with self.subTest(fps=fps, move=move):
                    reply = self.preview({"duration": 1, **move}, fps=fps)
                    self.assertEqual(reply["error"]["data"]["code"], "input.invalid")
                    self.assertEqual(os.listdir(self.out), ["plan.json"])

    def test_camera_can_pass_beside_target(self):
        reply = self.preview({"duration": 1, "camera": [[0.5, 1, 2], [0.5, 1, -2]]})
        self.assertIn("video", reply["result"]["outputs"])

    def test_bad_shot_plans(self):
        for plan in [{"duration": 3600}, {"duration": 1, "actors": []},
                     {"duration": 1, "camera": [[0, 1], [0, 0, 0]]},
                     {"duration": 1, "camera": [[0, 6, 0]] * 2},
                     {"duration": 1, "target": [[101, 0, 0]] * 2},
                     {"duration": 1, "padding": " " * 65536}]:
            with self.subTest(keys=list(plan)):
                self.assertEqual(self.preview(plan)["error"]["data"]["code"], "input.invalid")

    def test_encoder_failure_preserves_previous_output(self):
        path = os.path.join(self.out, "plan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"duration": 1}, f)
        output = os.path.join(self.out, "blocking.mp4")
        with open(output, "wb") as f:
            f.write(b"previous")
        with patch("cv2.VideoWriter") as writer, self.assertRaises(adapter.ProviderError) as raised:
            writer.return_value.isOpened.return_value = False
            adapter.preview(path, {"fps": 24, "portrait": False, "vertical_fov": 42}, self.out)
        self.assertIn("MP4", raised.exception.fix)
        with open(output, "rb") as f:
            self.assertEqual(f.read(), b"previous")
        self.assertEqual(sorted(os.listdir(self.out)), ["blocking.mp4", "plan.json"])

    def test_front_marker_occludes_rear(self):
        import blocking
        import numpy as np
        eye = np.array([[0, 1, 6]] * 2)
        target = np.array([[0, 1, 0]] * 2)
        near = np.array([[0, 0, 1]] * 2)
        far = np.array([[0, 0, 0]] * 2)
        front = blocking.frame((640, 360), 400, eye, target, [near, far], 0)
        reverse = blocking.frame((640, 360), 400, eye, target, [far, near], 0)
        self.assertGreater(front[165, 320, 2], reverse[165, 320, 2])


class Faces(unittest.TestCase):
    def test_one_moving_face_is_one_track_that_follows_it(self):
        found = ask(os.path.join(FIXTURES, "video", "face.mp4"))
        self.assertEqual((found["count"], found["width"], found["height"]), (1, 480, 270))
        boxes = found["faces"][0]["boxes"]
        self.assertGreater(len(boxes), 20)
        for time, x, _y, _w, _h in boxes:                      # the test face moves 100 pixels a second
            self.assertAlmostEqual((x - boxes[0][1]) * 480, 100 * time, delta=5)

    def test_the_same_video_gives_the_same_answer(self):
        path = os.path.join(FIXTURES, "video", "face.mp4")
        self.assertEqual(ask(path), ask(path))

    def test_a_phone_held_upright_is_seen_upright(self):
        import struct
        with open(os.path.join(FIXTURES, "video", "face.mp4"), "rb") as f:
            data = f.read()
        flat = struct.pack(">9i", 65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30)
        track = data.index(flat, data.index(b"tkhd"))                      # the picture's own turn, not the movie's
        turned = struct.pack(">9i", 0, 65536, 0, -65536, 0, 0, 270 << 16, 0, 1 << 30)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "turned.mp4")
            with open(path, "wb") as f:
                f.write(data[:track] + turned + data[track + 36:])
            found = ask(path)
        self.assertEqual((found["width"], found["height"]), (270, 480))

    def test_no_faces_is_an_answer_not_an_error(self):
        self.assertEqual(ask(os.path.join(FIXTURES, "video", "clip.mp4"))["faces"], [])

    def test_a_file_that_is_not_a_video_says_so(self):
        self.assertEqual(ask(os.path.join(FIXTURES, "text", "sample.txt"))["code"], "input.unreadable")


class Joining(unittest.TestCase):
    def test_brief_sightings_are_available_without_changing_the_camera_tracks(self):
        steady, brief = (0.1, 0.2, 0.1, 0.2), (0.7, 0.2, 0.1, 0.2)
        seen = [(0, [steady]), (0.1, [steady, brief]), (0.2, [steady, brief]), (0.3, [steady])]
        with tempfile.TemporaryDirectory() as folder, patch.object(adapter, "look", return_value=(seen, SIZE, 0.4)):
            output = adapter.track_faces("input.mp4", {}, folder)["faces"]
            with open(output["path"], encoding="utf-8") as f:
                data = json.load(f)
        self.assertEqual(data["count"], 1)
        self.assertEqual(len(data["faces"][0]["boxes"]), 4)
        self.assertEqual(data["brief"][0]["boxes"], [[0.1, *brief], [0.2, *brief]])

    def test_a_fast_mover_stays_one_face(self):
        seen = [(n / 8, [(0.05 + 0.08 * n, 0.4, 0.05, 0.07)]) for n in range(11)]
        self.assertEqual([len(t) for t in adapter.join(seen, SIZE)], [11])

    def test_two_people_side_by_side_do_not_swap(self):
        seen = [(n / 8, sorted([(0.3 + 0.002 * n, 0.4, 0.08, 0.1), (0.5 - 0.002 * n, 0.4, 0.08, 0.1)])) for n in range(20)]
        for track in adapter.join(seen, SIZE):
            self.assertLess(max(abs(a[1] - b[1]) for a, b in zip(track, track[1:])), 0.01)

    def test_a_turned_head_is_the_same_face_and_a_glimpse_is_nothing(self):
        face = (0.4, 0.4, 0.08, 0.1)
        seen = [(n / 8, [face] if not 5 < n < 10 else []) for n in range(20)] + [(2.5, [face, (0.9, 0.9, 0.02, 0.03)])]
        self.assertEqual(len(adapter.join(seen, SIZE)), 1)


if __name__ == "__main__":
    unittest.main()
