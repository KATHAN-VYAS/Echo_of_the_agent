import json, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock
import setupbench_batch as b


def fake(code=0, text=""):
    calls = []
    def runner(cmd, **kw):
        calls.append(cmd[1:])
        return subprocess.CompletedProcess(cmd, code, text, "")
    return runner, calls


class Cleanup(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.run = self.tmp / "run"; self.run.mkdir()
        (self.run / "environment.json").write_text(json.dumps({"container_id": "abc", "image_id": "sha256:img"}))
        self.patch = mock.patch.object(b, "docker_bin", return_value="docker"); self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_removes_container_and_tracks_image(self):
        r, calls = fake(); images = set()
        res = b.cleanup_case(self.tmp, "c", {"status": "completed", "bom": None, "success": False}, self.run, images, r)
        # completed without a BOM must be kept, not deleted
        self.assertEqual(res["container"], "kept"); self.assertEqual(calls, [])
        bom = self.tmp / "x.cdx.json"; bom.write_text("{}")
        res = b.cleanup_case(self.tmp, "c", {"status": "completed", "bom": str(bom)}, self.run, images, r)
        self.assertEqual(res, {"container": "removed"}); self.assertEqual(calls, [["rm", "-f", "-v", "abc"]])
        self.assertEqual(images, {"sha256:img"})

    def test_failed_case_container_removed_without_bom(self):
        r, calls = fake()
        res = b.cleanup_case(self.tmp, "c", {"status": "agent_interrupted"}, self.run, set(), r)
        self.assertEqual(res["container"], "removed")

    def test_absent_and_failure(self):
        r, _ = fake(1, "Error: No such container: abc")
        self.assertEqual(b.cleanup_case(self.tmp, "c", {"status": "interrupted"}, self.run, set(), r)["container"], "absent")
        r, _ = fake(1, "boom")
        self.assertEqual(b.cleanup_case(self.tmp, "c", {"status": "interrupted"}, self.run, set(), r)["container"], "removal_failed")

    def test_no_container(self):
        empty = self.tmp / "e"; empty.mkdir()
        self.assertEqual(b.cleanup_case(self.tmp, "c", {}, empty, set())["container"], "none_created")

    def test_images(self):
        r, calls = fake()
        removed, failed = b.cleanup_images({"i1", "i2"}, r)
        self.assertEqual((len(removed), failed), (2, []))
        r, _ = fake(1, "conflict: image is being used")
        self.assertEqual(b.cleanup_images({"i1"}, r)[1], ["i1"])


if __name__ == "__main__":
    unittest.main()
