"""Контракты коррекции парковки оси Y на AD5X."""
from copy import deepcopy
from unittest.mock import patch

from harness import MatrixCase
from historical_test import ContractViolation, Mutation, mutate_config


AD5X_HOMING_MUTATIONS = (
    Mutation("ad5x_fix_g28_no_query", "искусственная / опрос концевиков", "default",
             "AD5X", False, "gcode_macro _FIX_G28",
             "QUERY_ENDSTOPS", "", "ad5x_homing.query"),
    Mutation("ad5x_fix_g28_clamp_trash", "искусственная / положение в корзине", "default",
             "AD5X", True, "gcode_macro _FIX_END_G28",
             " and printer.gcode_move.gcode_position.y != -20", "", "ad5x_homing.position"),
    Mutation("ad5x_fix_g28_restore_move", "искусственная / восстановление состояния", "default",
             "AD5X", False, "gcode_macro _FIX_END_G28",
             "RESTORE_GCODE_STATE MOVE=0 NAME=fix_g28",
             "RESTORE_GCODE_STATE MOVE=1 NAME=fix_g28", "ad5x_homing.position"),
)


class Ad5xHomingTest(MatrixCase):
    def runTest(self, mutation=None):
        if self.profile.repo != "z_ad5x":
            self.skipTest("Коррекция парковки AD5X")

        if mutation is None:
            macros = self.macros()
        else:
            original = self.context.config

            def config(*args):
                tree, cfg, directory = original(*args)
                cfg = deepcopy(cfg)
                mutate_config(cfg, mutation)
                return tree, cfg, directory

            with patch.object(self.context, "config", config):
                macros = self.macros()

        commands = macros.render("_FIX_G28")
        if commands != ["QUERY_ENDSTOPS", "G4 P500", "M114", "G4 P500", "_FIX_END_G28"]:
            raise ContractViolation("ad5x_homing.query", f"_FIX_G28: {commands!r}")

        printer = macros.printer
        client = printer["gcode_macro _CLIENT_VARIABLE"]
        min_y, max_y = client["min_y"], client["max_y"]
        retreat = [
            'RESPOND PREFIX="info" MSG="G28 Trigger"',
            "SET_KINEMATIC_POSITION Y=0", "G1 Y-20 F1000", "M400",
        ]
        for axes, y, endstop_y, stepper_y, moves in (
            ("xy", min_y - 1, 0, 0, [f"G1 Y{min_y} F2000", "M400"]),
            ("xy", max_y + 1, 0, 0, [f"G1 Y{max_y} F2000", "M400"]),
            ("xy", (min_y + max_y) / 2, 0, 0, []),
            ("xy", -20, 0, 0, []),
            ("x", 0, 0, 0, []),
            ("x", 0, 1, 0, retreat + ["G28.1 Y", "M400"]),
            ("", 0, 0, 1, retreat + ["G28.1 X", "M400", "G28.1 Y", "M400"]),
        ):
            printer["toolhead"]["homed_axes"] = axes
            printer["gcode_move"]["gcode_position"]["y"] = y
            printer["query_endstops"] = {"last_query": {"y": endstop_y, "stepper_y": stepper_y}}
            commands = macros.render("_FIX_END_G28")
            expected = ["M400", "SAVE_GCODE_STATE NAME=fix_g28", "G90", *moves,
                        "RESTORE_GCODE_STATE MOVE=0 NAME=fix_g28"]
            if commands != expected:
                raise ContractViolation(
                    "ad5x_homing.position",
                    f"_FIX_END_G28: axes={axes!r}, Y={y}, endstops={endstop_y}/{stepper_y}, "
                    f"ожидалось {expected!r}, получено {commands!r}",
                )
