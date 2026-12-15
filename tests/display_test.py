"""Экран, подсветка, звук и первоначальная настройка."""
from harness import MatrixCase


class DisplayTest(MatrixCase):
    SCENARIOS = (
        ("default", {}),
        ("configured", {"load_zoffset": 0, "skip_lang": 1, "skip_global": 1,
                        "skip_plugins": 1, "skip_recommend": 0}),
        ("recommend_done", {"skip_lang": 1, "skip_global": 1, "skip_plugins": 1,
                            "skip_recommend": 1}),
    )

    def runTest(self):
        m = self.macros()
        self.assertEqual(m.render("LED_ON"), ["SET_LED LED=chamber_led WHITE=1"])
        self.assertEqual(m.render("LED_OFF"), ["SET_LED LED=chamber_led WHITE=0"])
        self.assertEqual(m.render("LED"), ["SET_LED LED=chamber_led WHITE=0.5"])
        for percent in (0, 10, 100):
            self.assertEqual(m.render("LED", S=percent),
                             [f"SET_LED LED=chamber_led WHITE={percent / 100}"])
        m.host.set_variable("SET_LED", "allowed", "False")
        self.assertEqual(m.render("SET_LED", LED="chamber_led", WHITE=1), [])
        m.host.set_variable("SET_LED", "allowed", "True")
        self.assertEqual(m.render("SET_LED", LED="chamber_led", WHITE=1),
                         ["_SET_LED LED=chamber_led WHITE=1"])
        self.assertEqual(m.render("PLAY_MIDI"),
                         ['RUN_SHELL_COMMAND CMD=audio_midi PARAMS="For_Elise.mid"'])
        trace = m.host.execute("MUTE\nPLAY_MIDI FILE=test.mid\nMUTE MUTE=0\nPLAY_MIDI FILE=test.mid",
                               external={"RUN_SHELL_COMMAND"})
        calls = [line for kind, name, line in trace if kind == "external"]
        self.assertEqual(calls, ['RUN_SHELL_COMMAND CMD=audio_midi PARAMS="test.mid"'])
        self.assertEqual(m.host.objects["gcode_macro PLAY_MIDI"].variables["mute"], 0)
        self.assertEqual(m.render("DISPLAY_ON"),
                         ["SAVE_VARIABLE VARIABLE=display_off VALUE=0",
                          'RUN_SHELL_COMMAND CMD=zdisplay PARAMS="on"'])
        for guppy, helix, rivet, expected in ((1, 0, 0, "guppy"), (0, 1, 0, "helix"),
                                             (0, 0, 1, "rivet"), (0, 0, 0, None),
                                             (1, 1, 1, "helix")):
            commands = m.render("DISPLAY_OFF", GUPPY=guppy, HELIX=helix, RIVET=rivet)
            self.assertEqual(commands[0], "SAVE_VARIABLE VARIABLE=display_off VALUE=1")
            for name in ("guppy", "helix", "rivet"):
                self.assertIn(f"SAVE_VARIABLE VARIABLE={name} VALUE={int(name == expected)}", commands)
            self.assertEqual(commands[-1],
                             'RUN_SHELL_COMMAND CMD=zdisplay PARAMS="' + ("guppy" if expected else "off") + '"')
            hint = any("SAVE_ZMOD_DATA LOAD_ZOFFSET=1" in c for c in commands)
            self.assertEqual(hint, expected is not None and m.variables.get("load_zoffset", 1) == 0)
        if not self.screen:
            for guppy, helix, rivet in ((1, 0, 0), (0, 1, 0), (0, 0, 1), (0, 0, 0)):
                m.variables.update(guppy=guppy, helix=helix, rivet=rivet)
                self.assertEqual('RUN_SHELL_COMMAND CMD=zdisplay PARAMS="test"' in m.render("RESTART_SCREEN"),
                                 bool(guppy or helix or rivet))
        self.assertEqual(m.render("LANG", LANG="en"), ["_LANG LANG=en"])
        self.assertIn('RESPOND TYPE=command MSG="action:prompt_show"', m.render("_LANG"))
        self.assertEqual('RESPOND TYPE=command MSG="action:prompt_show"' in m.render("_LANG", SKIP=0),
                         m.variables.get("skip_lang", 0) == 0)
        chosen = m.render("_LANG", LANG="ru", I=1)
        self.assertIn("SAVE_VARIABLE VARIABLE=skip_lang VALUE=1", chosen)
        self.assertEqual(chosen[-1], 'RUN_SHELL_COMMAND CMD=zlang PARAMS="ru"')
        message = m.render("_SHOW_MSG", TITLE="Test", MSG="Text", COMMAND="M400",
                           COMMAND_REBOOT="REBOOT")
        self.assertIn('RESPOND TYPE=command MSG="action:prompt_begin Test"', message)
        self.assertIn('RESPOND TYPE=command MSG="action:prompt_footer_button OK|M400|primary"', message)
        self.assertIn('RESPOND TYPE=command MSG="action:prompt_footer_button REBOOT|REBOOT|red"', message)
        recommended = all(m.variables.get(k, 0) == 1 for k in ("skip_global", "skip_lang", "skip_plugins"))
        recommended &= m.variables.get("skip_recommend", 0) == 0
        self.assertEqual('RESPOND TYPE=command MSG="action:prompt_show"' in m.render("_RECOMMEND"),
                         recommended)
        for enable in (0, 1):
            commands = m.render("_RECOMMEND", CLOSE=1, ENABLE=enable)
            self.assertIn("SAVE_VARIABLE VARIABLE=skip_recommend VALUE=1", commands)
            self.assertEqual("ENABLE_PLUGIN name=recommend" in commands, bool(enable))
        self.assertIn('RUN_SHELL_COMMAND CMD=zprint PARAMS="CLOSE CLOSE"', m.render("FAST_CLOSE_DIALOGS"))
        close = m.render("CLOSE_DIALOGS")
        self.assertIn("RUN_SHELL_COMMAND CMD=close_dialogs" if m.printer["gcode_macro _CLIENT_VARIABLE"]["ad5m"]
                      else "FAST_CLOSE_DIALOGS", close)
