"""Реальные цепочки ручного движения и восстановления состояния G-code."""
from copy import deepcopy
from unittest.mock import patch

from harness import MatrixCase
from historical_test import ContractViolation, Mutation, mutate_config
from motion_model import MotionModel


MOTION_MUTATIONS = (
    Mutation("motion_state_no_restore", "искусственная / состояние G-code",
             "standby_G90_M82", "AD5M-switch", False, "gcode_macro _CLIENT_LINEAR_MOVE",
             "RESTORE_GCODE_STATE MOVE=0 NAME=_client_movement",
             "", "motion.state"),
    Mutation("motion_state_move_back", "искусственная / MOVE",
             "standby_G90_M82", "AD5M-switch", False, "gcode_macro _CLIENT_LINEAR_MOVE",
             "RESTORE_GCODE_STATE MOVE=0 NAME=_client_movement",
             "RESTORE_GCODE_STATE MOVE=1 NAME=_client_movement", "motion.position"),
    Mutation("motion_state_no_clamp", "искусственная / предел X",
             "standby_G90_M82", "AD5M-switch", False, "gcode_macro _CLIENT_LINEAR_MOVE",
             "[ [params.X|float, client.max_x]  |min, client.min_x]| max",
             "params.X|float", "motion.position"),
    Mutation("motion_state_printing", "искусственная / блокировка движения",
             "printing_G90_M82", "AD5M-switch", False, "gcode_macro _CLIENT_LINEAR_MOVE",
             "printer.print_stats.state != 'printing'", "true", "motion.printing"),
)


class MotionStateTest(MatrixCase):
    SCENARIOS = tuple(
        (f"{state}_{coord}_{extrude}", {})
        for state in ("standby", "paused", "printing")
        for coord in ("G90", "G91")
        for extrude in ("M82", "M83")
    )

    def runTest(self, mutation=None):
        if mutation is None:
            m = self.macros()
        else:
            original = self.context.config

            def config(*args):
                tree, cfg, directory = original(*args)
                cfg = deepcopy(cfg)
                mutate_config(cfg, mutation)
                return tree, cfg, directory

            with patch.object(self.context, "config", config):
                m = self.macros()
        _, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        state, coord, extrude = self.scenario.split("_")
        m.printer["print_stats"]["state"] = state
        client = m.printer["gcode_macro _CLIENT_VARIABLE"]
        low_x, high_x = client["min_x"], client["max_x"]
        low_y, high_y = client["min_y"], client["max_y"]
        x, y = (low_x + high_x) / 2., (low_y + high_y) / 2.
        z_max = 256 if client["c5pro"] else min(
            m.printer["gcode_macro G28"].get("z", 220), 220)
        model = MotionModel(m, directory, (x, y, 10., 0.))
        move = model.gcode_move
        host = m.host
        external = ("M400", "RESPOND")
        host.execute(f"G90\nM82\nG92 E7\nM220 S80\nM221 S95\n"
                     f"G1 F1200\n{coord}\n{extrude}", external=external)
        before = move.get_status()
        self.assertEqual(before["absolute_coordinates"], coord == "G90")
        self.assertEqual(before["absolute_extrude"], extrude == "M82")
        self.assertAlmostEqual(before["gcode_position"][3], 7.)
        model.moves.clear()

        # Реальное перемещение, затем экструзия и ограничение абсолютных координат.
        # После каждого вложенного макроса режимы и логическая E должны сохраниться.
        actions = (
            ("_CLIENT_LINEAR_MOVE X=3 Y=-2 Z=1 F=600", (x + 3, y - 2, 11., 0.)),
            ("_CLIENT_LINEAR_MOVE E=2 F=120", (x + 3, y - 2, 11., 1.9)),
            (f"_CLIENT_LINEAR_MOVE ABSOLUTE=1 X={high_x + 50} Y={low_y - 50} Z={z_max + 50} F=600",
             (high_x, low_y, z_max, 1.9)),
        )
        for index, (script, expected) in enumerate(actions, 1):
            host.execute(script, external=external)
            self.assertIn("_CLIENT_LINEAR_MOVE", host.chained)
            actual = move.get_status()
            if state == "printing" and model.moves:
                raise ContractViolation("motion.printing", "Ручное движение во время печати")
            for key in ("absolute_coordinates", "absolute_extrude", "homing_origin"):
                if actual[key] != before[key]:
                    raise ContractViolation("motion.state", f"Не восстановлено {key}")
            for key in ("speed", "speed_factor", "extrude_factor"):
                if abs(actual[key] - before[key]) > 1e-7:
                    raise ContractViolation("motion.state", f"Не восстановлено {key}")
            if abs(actual["gcode_position"][3] - 7.) > 1e-7:
                raise ContractViolation("motion.state", "Изменена логическая координата E")
            if state == "printing":
                expected = (x, y, 10., 0.)
            if (len(model.moves) != (0 if state == "printing" else index)
                    or any(abs(value - target) > 1e-7
                           for value, target in zip(model.position, expected))):
                raise ContractViolation("motion.position",
                                        f"Позиция {model.position}, ожидалось {expected}")
            self.assertEqual(tuple(actual["position"]), tuple(model.position))
            self.assertEqual(m.printer["print_stats"]["state"], state)

        # Проверяем штатную семантику MOVE=1 отдельно от механики PAUSE.
        saved = tuple(model.position)
        saved_status = move.get_status()
        host.execute("SAVE_GCODE_STATE NAME=test_restore\nG91\nM83\n"
                     "G1 Z-1 F120\nM220 S50\nM221 S110\n"
                     "RESTORE_GCODE_STATE NAME=test_restore MOVE=1",
                     external=external)
        self.assertEqual(tuple(model.position), saved)
        actual = move.get_status()
        for key in ("absolute_coordinates", "absolute_extrude", "homing_origin"):
            self.assertEqual(actual[key], saved_status[key], key)
        for key in ("speed", "speed_factor", "extrude_factor"):
            self.assertAlmostEqual(actual[key], saved_status[key], msg=key)
