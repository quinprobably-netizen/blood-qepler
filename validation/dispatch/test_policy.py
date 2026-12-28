"""A boundary sample must never earn the exhaustive comparison verdict."""
import contextlib
import hashlib
import io
import tempfile
import unittest
from pathlib import Path

import policy


class Coverage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path.home() / ".cache/tmp")
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "verdicts.tsv"
        self.oracle = {key: True for key in policy.POINTS}
        self.oracle[2, 5] = False
        self.sample = "".join(f"{n}\t{r}\t1\n" for n, r in sorted(policy.POINTS))
        self.complete = self.sample + "2\t5\t0\n"

    def compare(self, rows, **kwargs):
        self.path.write_bytes(rows.encode("ascii"))
        with contextlib.redirect_stdout(io.StringIO()) as log:
            policy.compare(self.oracle, self.path, **kwargs)
        return log.getvalue()

    def test_boundary_points_do_not_cover_intervening_rows(self):
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.compare(self.sample)

    def test_explicit_sample_must_still_cover_boundaries(self):
        with self.assertRaisesRegex(ValueError, "missing boundaries"):
            self.compare(self.sample.split("\n", 1)[1], subset=True)

    def test_sample_verdict_and_file_digest_are_unambiguous(self):
        output = self.compare(self.sample, subset=True)
        self.assertIn("subset", output)
        self.assertIn(hashlib.sha256(self.sample.encode()).hexdigest(), output)
        self.assertNotIn("exhaustive", output)

    def test_full_verdict_covers_reference_and_names_bytes(self):
        output = self.compare(self.complete)
        self.assertIn("exhaustive", output)
        self.assertIn(hashlib.sha256(self.complete.encode()).hexdigest(), output)

    def test_rejects_extra_duplicate_wrong_or_malformed(self):
        for suffix in ("0 5 0", "1 4 1", "2 5 1", "2 5 2", "2 5", "2 5 0 1", "2 5 X"):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                self.compare(self.sample + suffix + "\n")

    def test_extra_after_full_coverage_is_an_error(self):
        with self.assertRaises(ValueError):
            self.compare(self.complete + "2\t5\t0\n")


if __name__ == "__main__":
    unittest.main()
