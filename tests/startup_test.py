"""Первый запуск и перезапуск с реальным файлом переменных и delayed_gcode."""
import tempfile
from pathlib import Path
from types import SimpleNamespace

from harness import MatrixCase
from printer_boot import boot_printer, load_persistent_state, seed_variables


class StartupTest(MatrixCase):
    SCENARIOS = (
        ("clean", {}),
        ("legacy", {"zclear": "_CLEAR2"}),
        ("configured", {"clear": "_CLEAR2", "mesh_test": 3, "use_kamp": 1,
                        "force_md5": 0, "led": 75, "gcode_offsets": {"z": 0.29}, "skip_lang": 1,
                        "skip_global": 1, "skip_plugins": 2, "skip_recommend": 1,
                        "skip_link": 1, "save_filament_sensors": 1,
                        "e0_sensor": 0, "head_switch_sensor": 0, "ifs_motion_sensor": 1}),
        ("invalid", {"clear": "missing_macro", "mesh_test": 99, "use_kamp": 9}),
        ("screen_conflict", {"guppy": 1, "helix": 1, "rivet": 1}),
    )

    def runTest(self):
        tree, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            work = Path(path)
            variables_file = work / "variables.cfg"
            seed_variables(tree, variables_file, self.save_variables)
            native_file = work / "native.json"
            # Два независимых экземпляра: повторный запуск читает файл,
            # реально записанный первым, а не копию словаря из fixture.
            first, _, _ = self.boot(tree, directory, variables_file, native_file)
            second, m, calls = self.boot(tree, directory, variables_file, native_file)
            if self.scenario in ("clean", "screen_conflict"):
                # GET_ZMOD_DATA читает снимок переменных до SAVE_VARIABLE.
                # В первый запуск он сохраняет disable_priming, и на втором
                # условие вывода алгоритма очистки начинает выполняться.
                self.assertNotIn("clear", first)
                self.assertEqual(second, {**first, "clear": "LINE_PURGE"})
            else:
                self.assertEqual(second, first)
            expected_clear = "_CLEAR2" if self.scenario in ("legacy", "configured") else "LINE_PURGE"
            self.assertEqual(second["clear"], expected_clear)
            for key, expected in {
                "mesh_test": 3 if self.scenario == "configured" else 0,
                "use_kamp": int(self.scenario == "configured"),
                "force_md5": int(self.scenario != "configured"),
                "led": 75 if self.scenario == "configured" else 50,
                "disable_priming": 0,
                "display_off": int(not self.screen),
                "check_md5": 0,
            }.items():
                self.assertEqual(first[key], expected, key)
                self.assertEqual(second[key], expected, key)
            if self.scenario == "legacy":
                self.assertEqual(second["zclear"], "DISABLED")
            if self.scenario == "screen_conflict" and not self.screen:
                self.assertEqual(tuple(second[k] for k in ("guppy", "helix", "rivet")), (0, 1, 0))
            if self.scenario == "configured":
                for key in ("skip_lang", "skip_global", "skip_plugins", "skip_recommend",
                            "save_filament_sensors"):
                    self.assertEqual(second[key], self.save_variables[key], key)
                sensors = {params["SENSOR"]: int(params["ENABLE"]) for name, params, _ in calls
                           if name == "_SET_FILAMENT_SENSOR"}
                if self.profile.repo == "z_ff5m":
                    self.assertEqual(sensors["e0_sensor"], 0)
                elif self.profile.repo == "z_ad5x" and not self.screen:
                    self.assertEqual(sensors["head_switch_sensor"], 0)
                    self.assertEqual(sensors["ifs_motion_sensor"], 1)
                self.assertFalse(any(name == "RESPOND" and "Select language" in raw
                                     for name, _, raw in calls))
            # Настройки применены к последующей подготовке файла. Проверка
            # выполняется после реального старта и повторной загрузки с диска.
            m.host.set_variable("_KAMP_Settings", "fast", "False")
            commands = m.render("SDCARD_PRINT_FILE", FILENAME="test.gcode")
            scan = 'ZEXCLUDE FAST=1 SCAN_FIRST=1 FILENAME="test.gcode"'
            self.assertEqual(scan in commands, second["use_kamp"] == 1 or expected_clear == "LINE_PURGE")

    def boot(self, tree, directory, variables_file, native_file):
        m = self.macros()
        host, cfg = m.host, m.config
        dispatch = host.dispatch
        m.printer["print_stats"]["state"] = "standby"
        calls, chain = [], []
        host.objects["virtual_sdcard"] = SimpleNamespace(sdcard_dirname=str(variables_file.parent))
        module = load_persistent_state(m, tree, directory, variables_file, self.new)
        save = host.objects["save_variables"]

        def hardware(gcmd):
            calls.append((gcmd.get_command(), gcmd.get_command_parameters(),
                          gcmd.get_raw_command_parameters()))

        for section, macro in host.objects.items():
            if section.startswith("gcode_macro ") and hasattr(macro, "template"):
                def record(context, action=macro.template.run_gcode_from_command, alias=macro.alias):
                    chain.append(alias)
                    if alias == "SET_GCODE_OFFSET":
                        calls.append((alias, context["params"], context["rawparams"]))
                    action(context)
                    host.chained.add(alias)
                macro.template.run_gcode_from_command = record

        duration = (1. if self.screen else 4.) if self.profile.repo == "z_c5pro" else 10.
        boot_printer(m, directory, native_file, module, hardware, duration)
        for name in ("_FIX_CLEAR", "GET_ZMOD_DATA", "_LANG", "_GLOBAL", "_PLUGINS", "_RECOMMEND", "LED"):
            self.assertIn(name, chain)
        self.assertLess(chain.index("_FIX_CLEAR"), chain.index("GET_ZMOD_DATA"))
        self.assertLess(chain.index("GET_ZMOD_DATA"), chain.index("LED"))
        self.assertTrue(host.objects["gcode_macro SET_LED"].variables["allowed"])
        self.assertTrue(host.objects["gcode_macro _SHUTDOWN"].variables["trigger_allowed"])
        # SET_LED переименован штатным обработчиком connect, поэтому
        # конечная аппаратная команда записывается как _SET_LED.
        leds = [params for name, params, _ in calls if name == "_SET_LED"]
        self.assertEqual(len(leds), 1)
        self.assertAlmostEqual(float(leds[0]["WHITE"]), save.allVariables["led"] / 100)
        offset = [params for name, params, _ in calls if name == "SET_GCODE_OFFSET"]
        if self.profile.repo == "z_c5pro":
            self.assertEqual(offset, [])
        else:
            self.assertEqual(len(offset), 1)
            self.assertAlmostEqual(float(offset[0]["Z"]), 0.15 if self.profile.repo == "z_ff5m" else 0.125)
            self.assertEqual(offset[0]["START"], "1")
        applied = [params for name, params, _ in calls if name == "_SET_GCODE_OFFSET"]
        expected = 0 if self.screen or self.profile.repo == "z_c5pro" or "gcode_offsets" in save.allVariables else 1
        self.assertEqual(len(applied), expected)
        if applied:
            self.assertEqual(float(applied[0]["Z"]), 0.)
        dispatch.run_script("ZLOAD_VARIABLE")
        self.assertTrue(variables_file.is_file())
        return dict(save.allVariables), m, calls
