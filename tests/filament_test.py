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

        self.check_runout(m)

    def check_runout(self, m):
        p = m.printer
        client = p["gcode_macro _CLIENT_VARIABLE"]
        if m.config.has_section("gcode_macro _RUNOUT_ACTION"):
            sensor = client["runout_sensor"]
            p[sensor] = {"enabled": True, "filament_detected": False}
            p["print_stats"].update(state="printing", filament_used=0.)
            commands = m.render("_RUNOUT_ACTION")
            self.assertEqual(commands[0], "SET_GCODE_VARIABLE MACRO=_RUNOUT_ACTION VARIABLE=start_e VALUE=0.0")
            self.assertEqual(commands[-1], "UPDATE_DELAYED_GCODE ID=delayed_pause DURATION=1")
            self.assertEqual(m.render("_INSERT_ACTION"), [
                "UPDATE_DELAYED_GCODE ID=delayed_pause DURATION=0",
                "SET_GCODE_VARIABLE MACRO=_RUNOUT_ACTION VARIABLE=start_e VALUE=-1.0"])
            m.host.set_variable("_RUNOUT_ACTION", "start_e", "100.0")
            for limit in (250, 300, 600):
                if limit == 250:
                    m.variables.pop("runout_len", None)
                else:
                    m.variables["runout_len"] = limit
                for used, feature, pause in (
                        (limit - 50.1, "Sparse infill", False),
                        (limit - 50, "Sparse infill", True),
                        (limit - 50, "Internal infill", True),
                        (limit - 50, "FILL", True),
                        (limit - 1, "Internal solid infill", False),
                        (limit - 1, "Outer wall", False),
                        (limit - 1, None, False),
                        (limit, None, True)):
                    with self.subTest(limit=limit, used=used, feature=feature):
                        p["print_stats"]["filament_used"] = 100. + used
                        p["virtual_sdcard"].pop("feature", None)
                        if feature is not None:
                            p["virtual_sdcard"]["feature"] = feature
                        commands = self.render_delayed(m, "delayed_pause")
                        self.assertEqual("PAUSE" in commands, pause)
                        if pause:
                            self.assertEqual(commands[0],
                                "SET_GCODE_VARIABLE MACRO=_RUNOUT_ACTION VARIABLE=start_e VALUE=-1.0")
                        else:
                            self.assertEqual(commands, ["UPDATE_DELAYED_GCODE ID=delayed_pause DURATION=1"])
            m.variables["runout_len"] = 700
            p["print_stats"]["filament_used"] = 700.
            self.assertIn("PAUSE", self.render_delayed(m, "delayed_pause"))
            m.variables["runout_len"] = 0
            p["print_stats"]["filament_used"] = 100.
            self.assertIn("PAUSE", self.render_delayed(m, "delayed_pause"))
            for state, enabled, detected, paused in (
                    ("printing", True, True, False),
                    ("printing", False, False, False),
                    ("printing", True, False, True),
                    ("complete", True, False, False)):
                p["print_stats"]["state"] = state
                p[sensor].update(enabled=enabled, filament_detected=detected)
                p["pause_resume"]["is_paused"] = paused
                self.assertEqual(self.render_delayed(m, "delayed_pause"), [
                    "SET_GCODE_VARIABLE MACRO=_RUNOUT_ACTION VARIABLE=start_e VALUE=-1.0"])
            m.host.set_variable("_RUNOUT_ACTION", "start_e", "-1.0")
            self.assertEqual(self.render_delayed(m, "delayed_pause"), [])
            self.assertEqual(m.render("_RUNOUT_ACTION"), [])
        elif m.config.has_section("gcode_macro _WAIT_E_VARS"):
            p["print_stats"]["state"] = "printing"
            for t in range(4):
                m.host.set_variable("_WAIT_E_VARS", f"start_e{t}", "100.0")
                p[f"filament_switch_sensor fd_ex{t}"] = {"filament_detected": False}
                for limit in (600, 450):
                    m.host.set_variable("_WAIT_E_VARS", "len", str(float(limit)))
                    for used, feature, manual, change in (
                            (limit - 50.1, "Sparse infill", False, False),
                            (limit - 50, "Sparse infill", False, True),
                            (limit - 50, "Internal infill", False, True),
                            (limit - 50, "FILL", False, True),
                            (limit - 1, "Internal solid infill", False, False),
                            (limit - 1, "Outer wall", False, False),
                            (limit - 1, None, False, False),
                            (limit, None, False, True),
                            (limit - 50, "Sparse infill", True, False),
                            (limit, "Sparse infill", True, True)):
                        with self.subTest(tool=t, limit=limit, used=used, feature=feature, manual=manual):
                            p["print_stats"]["filament_used"] = 100. + used
                            p["virtual_sdcard"].pop("feature", None)
                            if feature is not None:
                                p["virtual_sdcard"]["feature"] = feature
                            m.host.set_variable("_WAIT_E_VARS", "not_pause", str(manual))
                            self.assertEqual(self.render_delayed(m, "_WAIT_E_CHECK"), [
                                f"_T_FIND_ANALOG T={t}" if change
                                else "UPDATE_DELAYED_GCODE ID=_WAIT_E_CHECK DURATION=2"])
                    p[f"filament_switch_sensor fd_ex{t}"]["filament_detected"] = True
                    m.host.set_variable("_WAIT_E_VARS", "not_pause", "True")
                    p["print_stats"]["filament_used"] = 100. + limit
                    self.assertEqual(self.render_delayed(m, "_WAIT_E_CHECK"), [
                        "_ENABLE_SENSOR",
                        f"SET_GCODE_VARIABLE MACRO=_WAIT_E_VARS VARIABLE=start_e{t} VALUE=0.0",
                        "SET_GCODE_VARIABLE MACRO=_WAIT_E_VARS VARIABLE=not_pause VALUE=False"])
                    p[f"filament_switch_sensor fd_ex{t}"]["filament_detected"] = False
                m.host.set_variable("_WAIT_E_VARS", f"start_e{t}", "0.0")
        # Датчик движения AD5M и штатная логика AD5X не меняются.

    @staticmethod
    def render_delayed(m, name):
        engine = m.host.objects["gcode_macro"]
        template = engine.load_template(m.host.section(m.config, "delayed_gcode " + name), "gcode")
        return [line.strip() for line in template.render().splitlines()
                if line.strip() and not line.lstrip().startswith(("#", ";"))]
