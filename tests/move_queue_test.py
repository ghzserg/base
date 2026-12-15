"""Регрессия планирования move queue (E0017): штатные C-исходники."""
import re
import subprocess
import tempfile
from pathlib import Path

from harness import BASE, MatrixCase, klipper_dir


class MoveQueueTest(MatrixCase):
    def runTest(self):
        source = klipper_dir(self.profile, self.new) / "chelper"
        compress = (source / "stepcompress.c").read_text()
        split = (source / "steppersync.c").is_file()
        flags = []
        if split:
            flags.append("-DSPLIT_SYNC")
        else:
            if re.search(r"add_move\(struct stepcompress \*sc,\s*uint64_t", compress):
                flags.append("-DADD_MOVE_HAS_CLOCK")
            if re.search(r"steppersync_flush\(struct steppersync \*ss,\s*uint64_t move_clock\s*,", compress):
                flags.append("-DFLUSH_HAS_HISTORY")
        with tempfile.TemporaryDirectory(prefix="move-queue-") as work:
            binary = Path(work) / "move_queue"
            subprocess.run(
                ["gcc", "-std=gnu11", "-O2", "-ffunction-sections", "-fdata-sections",
                 *flags, "-I", str(source), str(BASE / "tests/move_queue_test.c"),
                 str(source / "msgblock.c"), str(source / "pyhelper.c"),
                 "-Wl,--gc-sections", "-lm", "-pthread", "-o", str(binary)],
                check=True, timeout=60)
            result = subprocess.run([str(binary)], text=True, capture_output=True, timeout=20)
            print(result.stdout, end="", flush=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
