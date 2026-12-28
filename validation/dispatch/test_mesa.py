"""Only the selected, verified Mesa sources may enter the reference build."""
import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
import unittest

import mesa


class Sources(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(dir=Path.home()/".cache/tmp")
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.archive = self.root / "mesa.tar.gz"
        self.out = self.root / "files"
        self.name = "mesa-22.3.6/src/a.c"
        self.wanted = {self.name: hashlib.sha256(b"int a;").hexdigest()}

    def write_archive(self, *items):
        with tarfile.open(self.archive, "w:gz") as tar:
            for name, data in items:
                info = tarfile.TarInfo(name)
                if data is None:
                    info.type = tarfile.SYMTYPE
                    info.linkname = "a.c"
                    tar.addfile(info)
                else:
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
        return hashlib.sha256(self.archive.read_bytes()).hexdigest()

    def test_reconstruct_just_the_requested_set(self):
        pin = self.write_archive(("mesa-22.3.6/src/b.c", b"int b;"), (self.name, b"int a;"))
        mesa.restore(self.archive, pin, self.wanted, self.out)
        self.assertEqual((self.out/self.name).read_bytes(), b"int a;")
        self.assertEqual(list(p for p in self.out.rglob("*") if p.is_file()), [self.out/self.name])
        self.assertRaises(FileExistsError, mesa.restore, self.archive, pin, self.wanted, self.out)

    def test_rejects_incomplete_changed_repeated_or_indirect_files(self):
        for values in ((), (b"changed",), (b"int a;", b"int a;"), (None,)):
            with self.subTest(values=values):
                pin = self.write_archive(*[(self.name, data) for data in values])
                self.assertRaises(ValueError, mesa.restore, self.archive, pin, self.wanted, self.out)
                self.assertFalse(self.out.exists())

    def test_rejects_other_archive_and_unsafe_list_names(self):
        pin = self.write_archive((self.name, b"int a;"))
        self.assertRaises(ValueError, mesa.restore, self.archive, "0"*64, self.wanted, self.out)
        for name in ("../escape", "/absolute", "mesa-22.3.6/src/../../outside"):
            self.assertRaises(ValueError, mesa.restore, self.archive, pin, {name:pin}, self.out)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
