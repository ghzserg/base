"""Геометрия KAMP и сброс быстрого режима."""
from harness import MatrixCase


class KampTest(MatrixCase):
    def runTest(self):
        m = self.macros()
        p = m.printer
        # KAMP берётся из ветки конкретного принтера. Геометрия синтетическая,
        # размытие отключено, чтобы проверки не зависели от случайных чисел.
        kamp = p["gcode_macro _KAMP_Settings"]
        limits = p["configfile"]["settings"]["bed_mesh"]
        x, y = limits["mesh_min"]
        kamp.update(fast=True, fast_x_start=x + 20, fast_y_start=y + 20,
                    fast_x_end=x + 60, fast_y_end=y + 60,
                    mesh_margin=3.0, fuzz_amount=0.0)
        mesh = m.render("_KAMP_BED_MESH_CALIBRATE")
        line = next(c for c in mesh if c.startswith("_BED_MESH_CALIBRATE "))
        self.assertIn(f"mesh_min={x + 17.0},{y + 17.0}", line)
        self.assertIn(f"mesh_max={x + 63.0},{y + 63.0}", line)
        kamp["fast"] = False
        self.assertIn("SET_GCODE_VARIABLE MACRO=_KAMP_Settings VARIABLE=fast VALUE=0",
                      m.render("_SET_FAST_KAMP"))
