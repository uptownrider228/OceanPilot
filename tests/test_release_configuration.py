"""Deployment secret injection must not change explicit file-based diagnostics."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from safecube_client import SafecubeClient

class ReleaseConfigTests(unittest.TestCase):
    def test_tracking_secret_does_not_need_a_local_env_file(self):
        with patch.dict(os.environ, SAFECUBE_API_KEY="injected-fixture"), patch("safecube_client.dotenv_values", side_effect=AssertionError):
            with SafecubeClient.from_env() as client:
                self.assertEqual(client._key, "injected-fixture")

    def test_explicit_diagnostic_file_is_not_shadowed_by_environment(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, SAFECUBE_API_KEY="other-fixture"):
            path = Path(directory) / "test.env"
            path.write_text("SAFECUBE_API_KEY=file-fixture\n")
            with SafecubeClient.from_env(path) as client:
                self.assertEqual(client._key, "file-fixture")
