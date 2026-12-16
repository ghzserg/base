"""Геометрия KAMP и сброс быстрого режима."""
from harness import MatrixCase


class KampTest(MatrixCase):
    def runTest(self):
        m = self.macros()
        p = m.printer
        # KAMP берётся из ветки конкретного принтера. Геометрия синтетическая,
        # размытие отключено, чтобы проверки не зависели от случайных чисел.
        kamp = p["gcode_macro _KAMP_Settings"]
        # Вызов контейнера настроек не должен менять границы или запускать движение.
        before = dict(kamp)
        self.assertEqual(m.render("_KAMP_Settings"), [])
        self.assertEqual(p["gcode_macro _KAMP_Settings"], before)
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

        # Два объекта у противоположных углов: сетка не выходит за пределы стола.
        xmax, ymax = limits["mesh_max"]
        p["exclude_object"]["objects"] = [
            {"polygon": [[x, y], [x + 5, y + 5]]},
            {"polygon": [[xmax - 5, ymax - 5], [xmax, ymax]]},
        ]
        line = next(c for c in m.render("_KAMP_BED_MESH_CALIBRATE")
                    if c.startswith("_BED_MESH_CALIBRATE "))
        args = dict(token.split("=", 1) for token in line.split()[1:])
        self.assertEqual(tuple(map(float, args["mesh_min"].split(","))), (x, y))
        self.assertEqual(tuple(map(float, args["mesh_max"].split(","))), (xmax, ymax))
        counts = tuple(map(int, args["PROBE_COUNT"].split(",")))
        original = tuple(limits["probe_count"])
        if len(original) == 1:
            original *= 2
        self.assertEqual(counts, original)
        self.assertEqual(args["ALGORITHM"], "bicubic" if max(original) > 6 else "lagrange")
        # Пустой список после предыдущего файла должен вернуть полную сетку.
        p["exclude_object"]["objects"] = []
        empty = next(c for c in m.render("_KAMP_BED_MESH_CALIBRATE")
                     if c.startswith("_BED_MESH_CALIBRATE "))
        self.assertEqual(empty, line)
        self.assertIn("_CLEAR2", m.render("LINE_PURGE"))
        # Быстрый режим не зависит от списка объектов.
        kamp.update(fast=True, purge_margin=5., purge_amount=20.,
                    smart_park_height=5., purge_height=0.8, travel_speed=3000.)
        client = p["gcode_macro _CLIENT_VARIABLE"]
        px, py = float(client["min_x"]) + 20., float(client["min_y"]) + 20.
        kamp.update(fast_x_start=px, fast_y_start=py,
                    fast_x_end=px + 40., fast_y_end=py + 40.)
        p["toolhead"]["position"] = dict(x=px, y=py, z=0.)
        p["toolhead"]["axis_maximum"] = dict(x=float(client["max_x"]),
                                             y=float(client["max_y"]), z=0.)
        park = m.render("_SMART_PARK")
        xy = next(c for c in park if c.startswith("G0 X"))
        self.assertEqual(xy, f"G0 X{px - 5.} Y{py - 5.} F3000.0")
        self.assertLess(park.index("G0 Z5.0"), park.index(xy))
        self.assertIn("_LINE_PURGE", m.render("LINE_PURGE"))
        p["configfile"]["settings"].setdefault("extruder", {})["max_extrude_cross_section"] = 5.
        purge = m.render("_LINE_PURGE")
        self.assertIn(f"G0 X{px + 10.} Y{py - 5.}", purge)
        self.assertTrue(any(c.startswith(f"G1 X{px + 30.} E20.0 ") for c in purge))
        self.assertIn("RESTORE_GCODE_STATE NAME=Prepurge_State", purge)
        # У передней границы стола линия поворачивает вдоль Y.
        kamp.update(fast_y_start=py - 20., fast_y_end=py + 20.)
        purge = m.render("_LINE_PURGE")
        self.assertTrue(any(c.startswith(f"G1 Y{py + 10.} E20.0 ") for c in purge))
        p["configfile"]["settings"]["extruder"]["max_extrude_cross_section"] = 4.
        self.assertFalse(any(c.startswith(("G0 ", "G1 ")) for c in m.render("_LINE_PURGE")))

        # Резервные линии очистки KAMP: координаты зависят от семейства.
        ad5m = bool(client["ad5m"])
        for macro, moves in (
                ("_CLEAR2", ["G1 X20 E9 F1000", "G1 X-60 E12.5 F1000"] if ad5m
                 else ["G1 X130 E9 F1000", "G1 X50 E12.5 F1000"]),
                ("_CLEAR3", ["G1 X20 E9 F1000", "G1 X-60 E12.5 F1000"] if ad5m
                 else ["G1 X130 E9 F1000", "G1 X50 E12.5 F1000"]),
                ("_CLEAR4", ["G1 Y-39 E9 F1000", "G1 Y-99 E12.5 F1000"] if ad5m
                 else ["G1 Y71 E9 F1000", "G1 Y11 E12.5 F1000"])):
            commands = m.render(macro)
            self.assertLess(commands.index("G90"), commands.index(moves[0]))
            self.assertLess(commands.index("M83"), commands.index(moves[0]))
            self.assertLess(commands.index(moves[0]), commands.index(moves[1]))
            self.assertEqual(commands[-1], "G92 E0")
