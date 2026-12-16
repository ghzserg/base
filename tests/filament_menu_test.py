"""Контракты команд цветов AD5X и диалога бесконечной катушки."""
from copy import deepcopy
from unittest.mock import patch

from harness import MatrixCase
from historical_test import ContractViolation, Mutation, mutate_config


FILAMENT_MENU_MUTATIONS = (
    Mutation("ad5x_color_silent", "искусственная / показ цветов", "default",
             "AD5X", True, "gcode_macro COLOR",
             "GET_ZCOLOR", "GET_ZCOLOR SILENT=1", "filament_menu.color"),
    Mutation("ad5x_color_reset_wrong_slot", "искусственная / сброс цветов", "default",
             "AD5X", False, "gcode_macro RESET_ZCOLOR",
             "CHANGE_ZCOLOR SLOT=4 HEX=F72224 TYPE=PLA",
             "CHANGE_ZCOLOR SLOT=3 HEX=F72224 TYPE=PLA", "filament_menu.reset"),
    Mutation("ad5x_runout_wrong_close", "искусственная / кнопка диалога", "default",
             "AD5X", True, "gcode_macro SET_RUNOUT",
             "|RESPOND TYPE=command MSG=action:prompt_end",
             "|RESPOND TYPE=command MSG=action:prompt_show", "filament_menu.runout"),
    Mutation("c5_runout_no_show", "искусственная / показ диалога", "default",
             "C5-Pro", False, "gcode_macro SET_RUNOUT",
             'RESPOND TYPE=command MSG="action:prompt_show"', "", "filament_menu.runout"),
)


class FilamentMenuTest(MatrixCase):
    def runTest(self, mutation=None):
        if self.profile.repo not in ("z_ad5x", "z_c5pro"):
            self.skipTest("Меню цветов и бесконечной катушки для AD5X и C5/C5 Pro")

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

        if self.profile.repo == "z_ad5x":
            color = macros.render("COLOR")
            if color != ["GET_ZCOLOR"]:
                raise ContractViolation("filament_menu.color", f"COLOR: {color!r}")
            reset = macros.render("RESET_ZCOLOR")
            if reset != [
                "RESPOND TYPE=command MSG=action:prompt_end",
                "CHANGE_ZCOLOR SLOT=1 HEX=FEF043 TYPE=PLA",
                "CHANGE_ZCOLOR SLOT=2 HEX=FFFFFF TYPE=PLA",
                "CHANGE_ZCOLOR SLOT=3 HEX=161616 TYPE=PLA",
                "CHANGE_ZCOLOR SLOT=4 HEX=F72224 TYPE=PLA",
            ]:
                raise ContractViolation("filament_menu.reset", f"RESET_ZCOLOR: {reset!r}")

        if self.lang == "ru":
            title = "Бесконечная катушка"
            message = "Замена подбирается по типу и цвету пластика"
            button = "Ок"
        else:
            title = "Infinite spool"
            message = "Replacement is picked by filament type and color"
            button = "OK"
        commands = macros.render("SET_RUNOUT")
        if commands != [
            f'RESPOND TYPE=command MSG="action:prompt_begin {title}"',
            f'RESPOND TYPE=command MSG="action:prompt_text {message}"',
            f'RESPOND TYPE=command MSG="action:prompt_footer_button {button}'
            '|RESPOND TYPE=command MSG=action:prompt_end"',
            'RESPOND TYPE=command MSG="action:prompt_show"',
        ]:
            raise ContractViolation("filament_menu.runout", f"SET_RUNOUT: {commands!r}")
