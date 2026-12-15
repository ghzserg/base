"""Ручная смена филамента, подача и cold pull."""
from harness import MatrixCase


class FilamentTest(MatrixCase):
    def runTest(self):
        m = self.macros()
        p = m.printer
        client = p["gcode_macro _CLIENT_VARIABLE"]
        for t in ((0, 3) if client["c5pro"] else (0,)):
            heater = "extruder" if t == 0 else f"extruder{t}"
            p[heater] = {"target": 215.}
            settings = p["configfile"]["settings"]
            settings["extruder"] = {"max_extrude_only_velocity": 10.}
            settings.setdefault(heater, {})["min_extrude_temp"] = 170.
            for trash in (0, 1):
                tool = f"_T_IN_ZCOLOR SLOT={t+1} NOCOLOR=1" if trash else f"_T_IN T={t}"
                change = m.render("M600", T=t, TRASH=trash)
                self.assertIn(tool, change)
                saved = "SET_GCODE_VARIABLE MACRO=M600 VARIABLE=zextruder_temp VALUE=215.0"
                self.assertLess(change.index(saved), change.index("PAUSE"))
                m.host.set_variable("M600", "zextruder_temp", "215.0")
                for name, state, distance in (("LOAD_FILAMENT", "load", 125.),
                                               ("UNLOAD_FILAMENT", "unload", -75.),
                                               ("PURGE_FILAMENT", "purge", 25.)):
                    commands = m.render(name, T=t, TRASH=trash)
                    self.assertIn(tool, commands)
                    move = next(c for c in commands if c.startswith("G1 E"))
                    self.assertEqual(float(move.split()[1][1:]), distance)
                    wait = f"TEMPERATURE_WAIT SENSOR={heater} MINIMUM={214. if name == 'LOAD_FILAMENT' else 215.}"
                    self.assertLess(commands.index(wait), commands.index(move))
                    self.assertLess(commands.index("_DISABLE_SENSOR"), commands.index(move))
                    self.assertLess(commands.index(move), commands.index("_ENABLE_SENSOR"))
                    self.assertEqual(commands[-1], f"RESTORE_GCODE_STATE MOVE=0 NAME={state}_state")
                load = m.render("LOAD_MATERIAL", T=t, TRASH=trash)
                self.assertIn(tool, load)
                self.assertIn("SET_GCODE_VARIABLE MACRO=LOAD_MATERIAL VARIABLE=initial_target_temp VALUE=215.0", load)
                self.assertEqual(load[-1], f"_LOAD_MATERIAL_SELECT T={t} TRASH={trash}")
                m.host.set_variable("LOAD_MATERIAL", "initial_target_temp", "215.0")
                self.assertEqual(m.render("_LOAD_MATERIAL_SELECT", T=t, TRASH=trash)[-1],
                                 f"_LOAD_MATERIAL_ACTION T={t} TRASH={trash}")
                p[heater]["target"] = 0.
                cold = m.render("_LOAD_MATERIAL_SELECT", T=t, TRASH=trash)
                self.assertFalse(any(c.startswith("TEMPERATURE_WAIT") for c in cold))
                self.assertTrue(any(f"_LOAD_MATERIAL_HEATUP TEMP=210 T={t} TRASH={trash}" in c for c in cold))
                heatup = m.render("_LOAD_MATERIAL_HEATUP", TEMP=240, T=t, TRASH=trash)
                self.assertLess(heatup.index(f"M104 S240.0 T{t}"),
                                heatup.index(f"TEMPERATURE_WAIT SENSOR={heater} MINIMUM=240.0"))
                self.assertEqual(heatup[-1], f"_LOAD_MATERIAL_ACTION T={t} TRASH={trash}")
                action = m.render("_LOAD_MATERIAL_ACTION", T=t, TRASH=trash)
                for command in ("LOAD_FILAMENT", "UNLOAD_FILAMENT", "PURGE_FILAMENT"):
                    self.assertTrue(any(f"|{command} T={t} TRASH={trash}|" in c for c in action))
                end = m.render("_LOAD_MATERIAL_END", T=t)
                self.assertIn(f"M104 S215.0 T{t}", end)
                self.assertEqual(end[-1], "RESTORE_GCODE_STATE MOVE=0 NAME=load_material_state")
                p[heater]["target"] = 215.
            self.assertEqual(m.render("_INTERACTIVE_LOAD_END")[-1], "RESUME")
            self.assertTrue(any(f"_COLDPULL_LOAD_MATERIAL T={t} TEMP=245 COLD=100" in c
                                for c in m.render("COLDPULL", T=t)))
            pull = m.render("_COLDPULL_LOAD_MATERIAL", T=t, TEMP=245, COLD=100)
            self.assertLess(pull.index(f"TEMPERATURE_WAIT SENSOR={heater} MINIMUM=245.0 MAXIMUM=255.0"),
                            pull.index("G1 E100 F100"))
            self.assertLess(pull.index(f"TEMPERATURE_WAIT SENSOR={heater} MINIMUM=98.0 MAXIMUM=102.0"),
                            pull.index("G1 E-70 F1500"))
            self.assertLess(pull.index("G1 E-70 F1500"), pull.index(f"M104 S0 T{t}"))
            self.assertEqual(pull[-1], "G92 E0")
            self.assertEqual(m.render("_COLDPULL_LOAD_MATERIAL_END"),
                             ['RESPOND TYPE=command MSG="action:prompt_end"'])
