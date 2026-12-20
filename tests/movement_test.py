"""Ограничение движения при печати и контроль возобновления."""
from harness import MatrixCase


class MovementTest(MatrixCase):
    def runTest(self):
        m = self.macros()
        p = m.printer
        client = p["gcode_macro _CLIENT_VARIABLE"]
        p["gcode_move"]["gcode_position"].update(x=20., y=30., z=5.)
        p["gcode_move"]["absolute_coordinates"] = True
        p["toolhead"]["homed_axes"] = "xyz"
        for state in ("printing", "paused", "standby"):
            p["print_stats"]["state"] = state
            p["pause_resume"]["is_paused"] = state == "paused"
            commands = m.render("_CLIENT_LINEAR_MOVE", ABSOLUTE=1, X=999, Y=-999, Z=-1, F=300)
            moves = [c.split() for c in commands if c.startswith("G1 ")]
            self.assertIn("SAVE_GCODE_STATE NAME=_client_movement", commands)
            self.assertEqual(commands[-1], "RESTORE_GCODE_STATE MOVE=0 NAME=_client_movement")
            if state == "printing":
                self.assertEqual(moves, [])
                self.assertNotIn("G90", commands)
            else:
                self.assertEqual(len(moves), 1)
                self.assertEqual(float(moves[0][1][1:]), client["max_x"])
                self.assertEqual(float(moves[0][2][1:]), client["min_y"])
                self.assertEqual(float(moves[0][3][1:]), 0.)
                self.assertIn("G90", commands)
                relative = m.render("_CLIENT_LINEAR_MOVE", X=-999, Z=-999, E=2, F=300)
                move = next(c.split() for c in relative if c.startswith("G1 "))
                self.assertEqual(float(move[1][1:]), client["min_x"] - 20.)
                self.assertEqual(float(move[2][1:]), -5.)
                self.assertIn("G91", relative)
                self.assertIn("M83", relative)
                self.assertIn("E2", move)
            for timeout in (1800, 1801, 600):
                idle = m.render("SET_IDLE_TIMEOUT", TIMEOUT=timeout)
                self.assertEqual(idle[-1], f"SET_IDLE_TIMEOUT_ORIG TIMEOUT={float(timeout)}")
                self.assertEqual("ZCONTROL_ON" in idle, state == "printing" and timeout == 1800)
        speed = m.render("_SPEED_SET", SPEED=80)
        self.assertIn("M220 S20.0", speed)
        self.assertIn("SET_GCODE_VARIABLE MACRO=_SPEED_SET VARIABLE=speed1 VALUE=40.0", speed)
        self.assertIn("SET_GCODE_VARIABLE MACRO=_SPEED_SET VARIABLE=speed2 VALUE=80", speed)
        self.assertLess(speed.index("UPDATE_DELAYED_GCODE ID=_SET_SPEED1 DURATION=60"),
                        speed.index("UPDATE_DELAYED_GCODE ID=_SET_SPEED2 DURATION=120"))
        if client["c5pro"]:
            self.assertEqual(m.render("G28", X=""), ['_T_G28 RAW="X="'])
            self.assertEqual(m.render("_HOME"), ["_T_G28"])
        else:
            self.assertEqual(m.render("G28"), ["_HOME"])
            self.assertIn("G28.1 X", m.render("G28", X=""))
            p["toolhead"]["homed_axes"] = ""
            y = m.render("G28", Y="")
            self.assertLess(y.index("G28.1 X"), y.index("G28.1 Y"))
            self.assertIn("_PRE_Z_G28", m.render("G28", Z=""))
            self.assertEqual(m.render("_PRE_Z_G28"), ["G28.1 Z", "M400", "_SVG28"])
            self.assertEqual(m.render("_SVG28"), ["SET_GCODE_VARIABLE MACRO=G28 VARIABLE=z VALUE=5.0"])
            home = m.render("_HOME")
            self.assertIn("MYG28" if client["ad5x"] else "_Z_G28", home)
        p["print_stats"]["state"] = "printing"
        for pause in (0, 1):
            commands = m.render("_SPAGHETTI_DETECTED", PAUSE=pause)
            self.assertIn("PAUSE", commands)
            self.assertTrue(any("action:prompt_show" in c for c in commands))
            self.assertFalse(any(c.startswith("RESPOND TYPE=error") for c in commands))
            self.assertTrue(any(c.startswith("_NOTIFY ") for c in commands))
        for state in ("paused", "standby"):
            p["print_stats"]["state"] = state
            self.assertEqual(m.render("_SPAGHETTI_DETECTED"), [])
            self.assertEqual(m.render("_SPAGHETTI_DIALOG"), ["RESPOND TYPE=command MSG=action:prompt_end"])
            commands = m.render("_SPAGHETTI_DIALOG", IGNORE=1)
            self.assertEqual("SPAGHETTI DO=IGNORE" in commands, state == "paused")
            self.assertNotIn("RESUME", commands)
            self.assertEqual(commands[0], "RESPOND TYPE=command MSG=action:prompt_end")
