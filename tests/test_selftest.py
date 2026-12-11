import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from wheelbridge.cli import main
from wheelbridge.config import load_config
from wheelbridge.selftest import run_selftest

TEMPLATE = Path(__file__).resolve().parent.parent / "wheel.toml"


class SelfTestTests(unittest.TestCase):
    def test_synthetic_scenario_and_template_pass(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            status = run_selftest(load_config(TEMPLATE))
        self.assertEqual(status, 0, buffer.getvalue())
        self.assertNotIn("FAIL", buffer.getvalue())

    def test_cli_test_command(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            status = main(["--config", str(TEMPLATE), "test"])
        self.assertEqual(status, 0, buffer.getvalue())

    def test_cli_reports_config_errors(self):
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".toml") as handle:
            handle.write("[steering]\nlock_deg = 'wide'\n")
            handle.flush()
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                status = main(["--config", handle.name, "test"])
            # The synthetic part still runs and passes; the config is reported.
            self.assertEqual(status, 0)
            self.assertIn("steering.lock_deg", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
