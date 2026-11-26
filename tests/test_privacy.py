"""Keep workstation-specific paths and account names out of the repository."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
WINDOWS_PATH = re.compile(rb"\b[a-z]:[\\/]+", re.IGNORECASE)
ACCOUNT_NAME = b"bc" + b"155"


def contains_private_text(value: bytes) -> bool:
    # NUL removal also exposes ASCII text embedded in UTF-16 files.
    value = value.replace(b"\0", b"")
    return ACCOUNT_NAME in value.lower() or WINDOWS_PATH.search(value) is not None


class RepositoryPrivacy(unittest.TestCase):
    @unittest.skipUnless(shutil.which("git") and (ROOT / ".git").exists(), "requires a Git checkout")
    def test_repository_files_contain_no_local_windows_paths(self):
        files = subprocess.check_output(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT,
        )
        for name in filter(None, files.split(b"\0")):
            self.assertFalse(contains_private_text(name), "A repository filename contains private text")
            path = ROOT / os.fsdecode(name)
            if path.is_file():
                with self.subTest(path=os.fsdecode(name)):
                    self.assertFalse(contains_private_text(path.read_bytes()), "File contains private text")
