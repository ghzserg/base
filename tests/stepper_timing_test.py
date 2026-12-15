"""Проверка времён шагов CoreXY по штатным конфигам и C-исходникам."""
import subprocess
from functools import lru_cache
from pathlib import Path

from harness import BASE, MatrixCase, klipper_dir


@lru_cache(maxsize=None)
def build(source, work):
    modern = (source / "steppersync.c").is_file()
    binary = work / ("stepper-timing-" + str(len(list(work.glob("stepper-timing-*")))))
    subprocess.run(
        ["gcc", "-std=gnu11", "-O2", "-ffunction-sections", "-fdata-sections",
         *(["-DSPLIT_SYNC"] if modern else []), "-I", str(source),
         str(BASE / "tests/stepper_timing_test.c"),
         *(str(source / name) for name in
           ("itersolve.c", "trapq.c", "kin_corexy.c", "msgblock.c", "pyhelper.c")),
         "-Wl,--gc-sections", "-lm", "-pthread", "-o", str(binary)],
        check=True, timeout=60)
    return binary


class StepperTimingTest(MatrixCase):
    def runTest(self):
        _, config, _ = self.context.config(self.profile, self.lang, self.screen, self.new)
        self.assertEqual(config.get("printer", "kinematics"), "corexy")
        distances = []
        for name in ("stepper_x", "stepper_y"):
            section = config[name]
            steps = section.getint("microsteps") * section.getint(
                "full_steps_per_rotation", fallback=200)
            for ratio in section.get("gear_ratio", "").split(","):
                if ratio.strip():
                    a, b = map(float, ratio.split(":"))
                    steps *= a / b
            distances.append(section.getfloat("rotation_distance") / steps)
        max_error = config.getfloat("mcu", "max_stepper_error", fallback=.000025)
        source = klipper_dir(self.profile, self.new) / "chelper"
        binary = build(source, Path(self.context.work))
        print(f"step_dist={distances}, max_stepper_error={max_error}, "
              f"max_velocity={config.get('printer', 'max_velocity')}, "
              f"max_accel={config.get('printer', 'max_accel')}", flush=True)
        result = subprocess.run(
            [str(binary), *(str(value) for value in (*distances, max_error))],
            text=True, capture_output=True, timeout=30)
        print(result.stdout, end="", flush=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
