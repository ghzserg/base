"""Смена инструмента: реальные макросы подготовки и возврата координат."""
from harness import MatrixCase
from motion_model import MotionModel


class ToolchangeStateTest(MatrixCase):
    SCENARIOS = tuple((f"tool_{tool}", {"use_trash_on_print": 1})
                      for tool in range(4))

    def runTest(self):
        if self.screen or self.profile.repo == "z_ff5m":
            self.skipTest("Цепочки смены проверяются на AD5X и C5 без родного экрана")
        m = self.macros()
        _, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        p = m.printer
        host = m.host
        target = int(self.scenario[-1])
        client = p["gcode_macro _CLIENT_VARIABLE"]
        low_x, high_x = client["min_x"], client["max_x"]
        low_y, high_y = client["min_y"], client["max_y"]
        x = low_x + (high_x - low_x) * (.25 if target & 1 else .75)
        y = low_y + (high_y - low_y) * (.25 if target & 2 else .75)
        position = (x, y, 12., 0.)
        model = MotionModel(m, directory, position)
        p["toolhead"].update(max_velocity=300., max_accel=5000., square_corner_velocity=5.)
        p["print_stats"].update(state="printing", info={"current_layer": 3})
        p["extruder"] = {"target": 210., "can_extrude": True}
        p["fan_generic fanM106"] = {"speed": .5}
        initial = (target + 1) % 4
        p["zmod_color"]["active_tool_id"] = initial
        external = ("M400", "RESPOND", "SET_VELOCITY_LIMIT")
        host.execute("G90\nM82\nG92 E7\nG1 F1200\nG91\nM83", external=external)
        before = model.gcode_move.get_status()

        if self.profile.repo == "z_ad5x":
            host.execute(f"_A_CHANGE_FILAMENT CHANNEL={target} RESTORE_TEMP=1 RESTORE_POSITION=1",
                         external=external, boundaries=("_CHANGE_FILAMENT",))
            self.assertIn("_A_CHANGE_FILAMENT", host.chained)
            data = p["gcode_macro END_CHANGE_FILAMENT"]["last_data"]
            self.assertEqual(data, {"restore_position": 1, "restore_temp": 1,
                                    "temp": 210, "fan_speed": .5, "channel": target})
            self.assertEqual(p["gcode_macro _RESTORE_MOTION_LIMITS"]["saved"], 1)
        else:
            host.execute(f"_A_CHANGE_FILAMENT T={target} RESTORE_TEMP=0 RESTORE_POSITION=1",
                         external=external,
                         boundaries=("SDCARD_SET_PAUSE_STATE", "_T_CHANGE_FILAMENT"))
            self.assertIn("_A_CHANGE_FILAMENT", host.chained)
            data = p["gcode_macro _B_CHANGE_FILAMENT"]
            self.assertEqual(data["t"], target)
            self.assertAlmostEqual(data["restore_e"], 7.)
            self.assertEqual(data["restore_position"], 1)
        self.assertAlmostEqual(model.position[2], position[2] + 5.)

        # Механика сообщила об успешной смене. Имитируем позицию у края,
        # а для C5 — выход из дока; захват и датчики доков здесь не проверяются.
        edge = low_y if target & 1 else high_y
        model.move((low_x, edge, model.position[2], 5.), 30.)
        model.gcode_move.reset_last_position()
        p["zmod_color"]["active_tool_id"] = target
        if self.profile.repo == "z_ad5x":
            host.execute("END_CHANGE_FILAMENT", external=external,
                         boundaries=("SDCARD_SET_CHANNEL", "SDCARD_CLEAR_REFUELLING",
                                     "IFS_MOTION_ON", "IFS_SWITCH_ON", "SET_FAN_SPEED",
                                     "SET_HEATER_TEMPERATURE", "TEMPERATURE_WAIT"))
            self.assertIn("_RESTORE_POSITION_AFTER_FILAMENT_CHANGE", host.chained)
            self.assertIn("_RESTORE_MOTION_LIMITS", host.chained)
            self.assertEqual(p["gcode_macro _RESTORE_MOTION_LIMITS"]["saved"], 0)
            self.assertEqual(p["gcode_macro END_CHANGE_FILAMENT"]["last_data"],
                             {"restore_position": 0, "restore_temp": 0,
                              "temp": 0, "fan_speed": 0, "channel": 99})
            saved = p["gcode_macro _RESTORE_POSITION_AFTER_FILAMENT_CHANGE"]
            for axis in "xyz":
                self.assertEqual(saved["restore_" + axis], -100)
        else:
            host.execute("_B_CHANGE_FILAMENT", external=external,
                         boundaries=("_T_IN", "_SET_FILAMENT_SENSOR",
                                     "RESET_FILAMENT_SENSOR", "SDCARD_CLEAR_REFUELLING",
                                     "SDCARD_SET_CHANNEL"))
            self.assertIn("_B_CHANGE_FILAMENT", host.chained)
            self.assertIn("_DISABLE_SENSOR", host.chained)
            self.assertIn("_ENABLE_SENSOR", host.chained)
            self.assertEqual(p["gcode_macro _B_CHANGE_FILAMENT"]["t"], -1)
        channels = [line for kind, name, line in host.trace
                    if name == "SDCARD_SET_CHANNEL" and kind == "boundary"]
        self.assertEqual(channels, [f"SDCARD_SET_CHANNEL CHANNEL={target}"])
        self.assertEqual(sum(name == "SDCARD_CLEAR_REFUELLING" for _, name, _ in host.trace), 1)
        self.assertEqual(p["print_stats"]["state"], "printing")
        for value, expected in zip(model.position[:3], position[:3]):
            self.assertAlmostEqual(value, expected)
        after = model.gcode_move.get_status()
        for key in ("absolute_coordinates", "absolute_extrude", "homing_origin"):
            self.assertEqual(after[key], before[key], key)
        for key in ("speed", "speed_factor", "extrude_factor"):
            self.assertAlmostEqual(after[key], before[key], msg=key)
        self.assertAlmostEqual(after["gcode_position"][3], 7.)
        self.assertAlmostEqual(model.position[3], 5.)
