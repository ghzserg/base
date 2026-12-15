"""Сохранение конфигов, перезагрузка и обновление: только рендер."""
from harness import MatrixCase


class MaintenanceTest(MatrixCase):
    SCENARIOS = (("default", {}), ("new_save", {"new_save_config": 1}))

    def runTest(self):
        m = self.macros()
        client = m.printer["gcode_macro _CLIENT_VARIABLE"]
        new = m.variables.get("new_save_config", 0) == 1
        self.assertEqual(m.render("_SAVE_CONFIG"), ["NEW_SAVE_CONFIG" if new else "SAVE_CONFIG"])
        commands = m.render("NEW_SAVE_CONFIG")
        restart = self.screen and client["ad5m"]
        self.assertEqual(commands[0], "M400")
        self.assertEqual(commands[-1], "RUN_SHELL_COMMAND CMD=restart_klipper" if restart else "SAVE_CONFIG")
        commands = m.render("SAVE_CONFIG")
        self.assertEqual(commands[0], "M400")
        self.assertEqual(commands[-1], "_ORIG_SAVE_CONFIG")
        for restore in (0, 1):
            kind = "restore" if restore else "not_restore"
            version = int(m.variables["klippernew"]) if client["ad5m"] else 0
            self.assertEqual(m.render("CHECK_SYSTEM", RESTORE=restore),
                             [f'RUN_SHELL_COMMAND CMD=zcheckmd5 PARAMS="{kind} {version}"'])
        for force, target in (("0", 0 if m.variables["klippernew"] else 1),
                              ("11", 0), ("12", 0), ("native", 0),
                              ("13", 1), ("14", 1), ("new", 1)):
            commands = m.render("UPDATE_MCU", FORCE=force)
            self.assertEqual(commands[-3:], ["G4 P5000", "M400",
                                             f'RUN_SHELL_COMMAND CMD=zmcu PARAMS="{target}"'])
            self.assertFalse(any(c.startswith("SAVE_VARIABLE") for c in commands))
        self.assertFalse(any("CMD=zmcu" in c for c in m.render("UPDATE_MCU", FORCE="invalid")))
        self.assertEqual(m.render("_SHUTDOWN"), [])
        m.host.set_variable("_SHUTDOWN", "trigger_allowed", "True")
        dialog = m.render("_SHUTDOWN")
        self.assertEqual("SET_PIN PIN=clear_power_off VALUE=1" in dialog, bool(client["ad5m"]))
        self.assertIn('RESPOND TYPE=command MSG="action:prompt_show"', dialog)
        shutdown = m.render("SHUTDOWN")
        self.assertLess(shutdown.index("BED_MESH_CLEAR FROM=SHUTDOWN"),
                        shutdown.index("RUN_SHELL_COMMAND CMD=run_power_off"))
        self.assertEqual(shutdown[-1], "RUN_SHELL_COMMAND CMD=poweroff")
        self.assertEqual("SET_PIN PIN=power_off VALUE=0" in shutdown, bool(client["ad5m"]))
        self.assertEqual(m.render("_REBOOT")[-1], "G4 P3000")
        reboot = m.render("REBOOT")
        self.assertEqual(reboot[:2], ["BED_MESH_CLEAR FROM=REBOOT", "M400"])
        self.assertIn("_REBOOT", reboot)
        self.assertEqual(reboot[-1], "RUN_SHELL_COMMAND CMD=reboot")
        for full in (0, 1):
            remove = m.render("REMOVE_ZMOD", FULL=full)
            flag = "FULL_REMOVE" if full else "REMOVE"
            self.assertEqual(remove[0], "CLEAR_EMMC")
            self.assertIn(f'RUN_SHELL_COMMAND CMD=ztouch PARAMS="/opt/config/mod/{flag}"', remove)
            self.assertEqual(remove[-1], "RUN_SHELL_COMMAND CMD=reboot")
        self.assertFalse(any(c.startswith("RUN_SHELL_COMMAND") for c in m.render("SKIP_ZMOD")))
        self.assertEqual(m.render("SKIP_ZMOD", MUTE=1)[-3:],
                         ['RUN_SHELL_COMMAND CMD=ztouch PARAMS="/opt/config/mod/SKIP_ZMOD"',
                          "RUN_SHELL_COMMAND CMD=sync", "RUN_SHELL_COMMAND CMD=poweroff"])
