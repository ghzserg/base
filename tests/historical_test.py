"""Регрессии по реальным исправлениям Z-Mod и критическим контрактам."""
from copy import deepcopy
from dataclasses import dataclass, replace
import re
from unittest.mock import patch

from harness import MatrixCase


class ContractViolation(AssertionError):
    """Нарушение проверенного поведения, а не авария стенда."""

    def __init__(self, code, detail):
        super().__init__(f"{code}: {detail}")
        self.code = code


@dataclass(frozen=True)
class Mutation:
    name: str
    source: str
    check: str
    profile: str
    screen: bool
    section: str
    fixed: str
    faulty: str
    expected: str
    occurrences: int = 1
    # Для нескольких одинаковых выражений заменяем только указанное.
    index: int = 0


# Обратные изменения из реальных коммитов. Для удалённых блоков
# используются эквивалентные старому поведению выражения.
MUTATIONS = (
    Mutation("md5_repeat_skip_3mf", "повторная печать G-code", "md5_repeat",
             "AD5M-switch", False, "gcode_macro _START_PRINT",
             "{% if 'unzip/' not in filename %}", "{% if '3mf_print/' not in filename and 'unzip/' not in filename %}", "md5.repeat"),
    Mutation("ifs_cycle_restore_z_missing", "zmod#895 / полный цикл", "ifs_cycle",
             "AD5X", False, "gcode_macro _RESTORE_POSITION_AFTER_FILAMENT_CHANGE",
             "G1 Z{restore_z} F30000", "", "ifs.cycle_xyz"),
    Mutation("ifs_cycle_restore_gcode_missing", "zmod#895 / полный цикл", "ifs_cycle",
             "AD5X", False, "gcode_macro _RESTORE_POSITION_AFTER_FILAMENT_CHANGE",
             "RESTORE_GCODE_STATE MOVE=0 NAME=change_filament", "", "ifs.cycle_gcode"),
    Mutation("ifs_cycle_restore_limits_missing", "zmod#895 / полный цикл", "ifs_cycle",
             "AD5X", False, "gcode_macro END_CHANGE_FILAMENT",
             "_RESTORE_MOTION_LIMITS", "", "ifs.cycle_limits"),
    Mutation("ifs_early_parking_missing", "zmod#895 / эксперимент", "ifs_early_parking",
             "AD5X", False, "gcode_macro _A_CHANGE_FILAMENT",
             "_MOVE_TO_CUT_PREPARE_POSITION", "",
             "ifs.early_order"),
    Mutation("ifs_early_parking_without_clearance", "zmod#895 / эксперимент", "ifs_early_parking",
             "AD5X", False, "gcode_macro _A_CHANGE_FILAMENT",
             'and "xyz" == printer.toolhead.homed_axes\n'
             'and printer.gcode_move.gcode_position.z + 5 <= 220 %}',
             'and "xyz" == printer.toolhead.homed_axes and true %}',
             "ifs.early_clearance"),
    Mutation("ifs_missing_z_lift", "zmod#895", "ifs_parking",
             "AD5X", False, "gcode_macro _A_CHANGE_FILAMENT",
             "G1 Z{printer.gcode_move.gcode_position.z + 5} F3000",
             "# G1 Z{printer.gcode_move.gcode_position.z + 5} F3000", "ifs.z_lift"),
    Mutation("ifs_z_limit", "zmod#895", "ifs_parking",
             "AD5X", False, "gcode_macro _A_CHANGE_FILAMENT",
             'and printer.gcode_move.gcode_position.z + 5 <= 220',
             'and true', "ifs.z_limit"),
    Mutation("ifs_cut_prepare_missing", "zmod#895", "ifs_parking",
             "AD5X", False, "gcode_macro _CUT_PRUTOK",
             "_MOVE_TO_CUT_PREPARE_POSITION", "# _MOVE_TO_CUT_PREPARE_POSITION",
             "ifs.cut_prepare"),
    Mutation("ifs_cut_state_missing", "zmod#895", "ifs_parking",
             "AD5X", False, "gcode_macro _CUT_PRUTOK",
             "SAVE_GCODE_STATE NAME=cut_filament_after_y_move",
             "# SAVE_GCODE_STATE NAME=cut_filament_after_y_move", "ifs.cut_state"),
    Mutation("clear_missing_fix", "base#50 / Jinja dict.clear", "clear_default",
             "AD5M-switch", False, "gcode_macro _FIX_CLEAR",
             "printer.save_variables.variables.get('clear', \"LINE_PURGE\")",
             "printer.save_variables.variables['clear']|default(\"LINE_PURGE\")", "clear.fix"),
    Mutation("clear_missing_scan", "base#50 / Jinja dict.clear", "clear_default",
             "AD5M-switch", False, "gcode_macro SDCARD_PRINT_FILE",
             "printer.save_variables.variables.get('clear', \"LINE_PURGE\")",
             "printer.save_variables.variables['clear']|default(\"LINE_PURGE\")", "clear.scan"),
    Mutation("clear_missing_start", "base#50 / Jinja dict.clear", "clear_default",
             "AD5M-switch", False, "gcode_macro _START_PRINT",
             "printer.save_variables.variables.get('clear', \"LINE_PURGE\")",
             "printer.save_variables.variables['clear']|default(\"LINE_PURGE\")", "clear.start"),
    Mutation("clear_missing_native_resume", "base#50 / Jinja dict.clear", "clear_default",
             "AD5M-switch", True, "gcode_macro M26",
             "printer.save_variables.variables.get('clear', \"LINE_PURGE\")",
             "printer.save_variables.variables['clear']|default(\"LINE_PURGE\")", "clear.resume"),
    Mutation("clear_missing_generated", "base#50 / Jinja dict.clear", "clear_default",
             "AD5M-switch", False, "gcode_macro GET_ZMOD_DATA",
             "printer.save_variables.variables.get('clear', \"LINE_PURGE\")",
             "printer.save_variables.variables['clear']|default(\"LINE_PURGE\")", "clear.report"),
    Mutation("start_print_check_undefined_delete", "base#42 / a5c6bf9", "md5_default",
             "AD5M-switch", False, "gcode_macro _CHECK_START_PRINT",
             r'''RUN_SHELL_COMMAND CMD=check_start_print PARAMS={'"%s"' % (filename.replace("'", "\\\'").replace(" ", "\ "))}''', r'''RUN_SHELL_COMMAND CMD=check_start_print PARAMS={'"%s %s"' % (filename.replace("'", "\\\'").replace(" ", "\ "), delete)}''', "md5.start_params"),
    Mutation("move_during_print", "base#42 / a5c6bf9", "movement",
             "AD5M-switch", False, "gcode_macro _CLIENT_LINEAR_MOVE",
             "printer.print_stats.state != 'printing'", "state != 'printing'",
             "move.printing"),
    Mutation("mesh_firmware_retract", "base#42 / a5c6bf9", "mesh_retract",
             "AD5M-switch", False, "gcode_macro _MESH_PROBE",
             "{% set RETRACT = 'G10' %}", "{% set RETRACT = G10 | string %}",
             "mesh.retract"),
    Mutation("mesh_firmware_unretract", "base#42 / a5c6bf9", "mesh_retract",
             "AD5M-switch", False, "gcode_macro _MESH_PROBE",
             "{% set UNRETRACT = 'G11' %}", "{% set UNRETRACT = G11 | string %}",
             "mesh.unretract"),
    Mutation("mesh_offset_sign", "base#43 / 2dd130d", "mesh_offset",
             "AD5M-switch", False, "gcode_macro _MESH_COMPARE",
             "min_z - last_probe + z_offset_klipper",
             "min_z - last_probe - z_offset_klipper", "mesh.delta", 2),
    Mutation("material_trash_lost", "base#43 / 2dd130d", "material",
             "C5-Pro", False, "gcode_macro LOAD_MATERIAL",
             "_LOAD_MATERIAL_SELECT T={t} TRASH={trash}",
             "_LOAD_MATERIAL_SELECT T={t}", "material.trash"),
    Mutation("material_wrong_target", "base#43 / 2dd130d", "material",
             "C5-Pro", False, "gcode_macro LOAD_MATERIAL",
             'VALUE={printer[heater].target}', 'VALUE={printer["extruder"].target}',
             "material.target"),
    Mutation("material_wrong_heater", "base#43 / 2dd130d", "material",
             "C5-Pro", False, "gcode_macro _LOAD_MATERIAL_SELECT",
             "printer[heater].target < printer.configfile.settings[heater].min_extrude_temp",
             'not printer["extruder"].target >= printer.configfile.settings[\'extruder\'].min_extrude_temp',
             "material.cold"),
    Mutation("material_sensor_before_tool", "base#21 / 316576b", "material",
             "C5-Pro", False, "gcode_macro LOAD_MATERIAL",
             "_DISABLE_SENSOR", "# _DISABLE_SENSOR", "material.sensor"),
    Mutation("pause_timer_ad5m", "base#43 / 2dd130d", "pause_timer",
             "AD5M-switch", True, "delayed_gcode _GOTO_PAUSE",
             "{% if printer.print_stats.state == 'paused' %}", "{% if true %}",
             "pause.timer"),
    Mutation("pause_timer_ad5x", "base#43 / 2dd130d", "pause_timer",
             "AD5X", True, "delayed_gcode _GOTO_PAUSE",
             "{% if printer.print_stats.state == 'paused' %}", "{% if true %}",
             "pause.timer"),
    Mutation("active_heater_timer", "base#43 / 2dd130d", "heater_timer",
             "C5-Pro", False, "delayed_gcode turn_off_extruder_t0",
             "and printer['zmod_color'].active_tool_id != 0", "and true",
             "heater.active"),
    Mutation("hot_heater_timer", "base#43 / 2dd130d", "heater_timer",
             "C5-Pro", False, "delayed_gcode turn_off_extruder_t0",
             "and 0 < printer.extruder.target < 180", "and true",
             "heater.hot"),
    Mutation("m104_stale_timer", "base#43 / 2dd130d", "heater_timer",
             "C5-Pro", False, "gcode_macro M104",
             '''{% if 0 <= T <= 3 %}
{% if printer.print_stats.state == "printing" and unused_time > 0 and 0 < S < 180 %}
UPDATE_DELAYED_GCODE ID=turn_off_extruder_t{T} DURATION={unused_time * 60}
{% else %}
UPDATE_DELAYED_GCODE ID=turn_off_extruder_t{T} DURATION=0
{% endif %}
{% endif %}''',
             '''{% if printer.print_stats.state == "printing" and unused_time > 0 %}
{% if S >= 180 %}
UPDATE_DELAYED_GCODE ID=turn_off_extruder_t{T} DURATION=0
{% elif S > 0 and S < 180 %}
{% set timeout_seconds = unused_time * 60 %}
UPDATE_DELAYED_GCODE ID=turn_off_extruder_t{T} DURATION={timeout_seconds}
{% endif %}
{% endif %}''', "heater.schedule"),
    Mutation("m109_stale_timer", "base#43 / 2dd130d", "heater_timer",
             "C5-Pro", False, "gcode_macro M109",
             '''{% if 0 <= T <= 3 %}
{% if printer.print_stats.state == "printing" and unused_time > 0 and 0 < S < 180 %}
UPDATE_DELAYED_GCODE ID=turn_off_extruder_t{T} DURATION={unused_time * 60}
{% else %}
UPDATE_DELAYED_GCODE ID=turn_off_extruder_t{T} DURATION=0
{% endif %}
{% endif %}''',
             '''{% if printer.print_stats.state == "printing" and unused_time > 0 %}
{% if S >= 180 %}
UPDATE_DELAYED_GCODE ID=turn_off_extruder_t{T} DURATION=0
{% elif S > 0 and S < 180 %}
{% set timeout_seconds = unused_time * 60 %}
UPDATE_DELAYED_GCODE ID=turn_off_extruder_t{T} DURATION={timeout_seconds}
{% endif %}
{% endif %}''', "heater.schedule"),
    Mutation("sensor_index_4", "base#43 / 2dd130d", "sensor_index",
             "C5-Pro", True, "gcode_macro _ENABLE_SENSOR",
             "0 <= t < 4", "t >= 0 and t <= 4", "sensor.index"),
    Mutation("mcu_force_type", "zmod#813 / d9368e4", "mcu_force",
             "AD5M-switch", False, "gcode_macro UPDATE_MCU",
             'current_klippernew == 0 and force == "0"',
             "current_klippernew == 0 and force == 0", "mcu.force"),
    Mutation("prepare_lost_params", "zmod#794 / 479575a", "prepare_params",
             "AD5X", False, "gcode_macro _PREPARE_PRINT",
             "_USER_PREPARE_PRINT {rawparams}", "_USER_PREPARE_PRINT",
             "prepare.params"),
    Mutation("sdcard_lost_params", "zmod#794 / 479575a", "prepare_params",
             "AD5X", False, "gcode_macro _ZSDCARD_PRINT_FILE",
             "_PREPARE_PRINT {rawparams}", "_PREPARE_PRINT", "prepare.sdcard"),
    Mutation("restore_motion_limits", "zmod#793 / 17946c1", "motion_limits",
             "AD5X", False, "gcode_macro _START_PRINT",
             "_RESTORE_MOTION_LIMITS", "_RESET_SPEED", "motion.restore"),
    Mutation("stale_filament_pause", "base#35 / 6924b43", "filament_reset",
             "C5-Pro", False, "gcode_macro START_PRINT",
             "SET_GCODE_VARIABLE MACRO=_WAIT_E_VARS VARIABLE=not_pause VALUE=False",
             "# SET_GCODE_VARIABLE MACRO=_WAIT_E_VARS VARIABLE=not_pause VALUE=False",
             "filament.reset"),
    Mutation("cancel_heaters", "искусственная", "stop_heaters",
             "AD5M-switch", False, "gcode_macro _STOP",
             "TURN_OFF_HEATERS", "# TURN_OFF_HEATERS", "stop.heaters"),
    Mutation("filament_sensor_restore", "искусственная", "filament_sensor",
             "AD5M-switch", False, "gcode_macro LOAD_FILAMENT",
             "_ENABLE_SENSOR", "# _ENABLE_SENSOR", "filament.sensor"),
)


# Эксперимент только на копии конфигурации стенда, не в рабочем макросе.
EARLY_PARKING = Mutation("ifs_early_trial", "zmod#895", "ifs_early_parking",
                         "AD5X", False, "gcode_macro _A_CHANGE_FILAMENT",
                         "SAVE_GCODE_STATE NAME=change_filament_after_z_move",
                         """SAVE_GCODE_STATE NAME=change_filament_after_z_move
{% if printer.print_stats.state == 'printing' and purge == 0
      and "xyz" == printer.toolhead.homed_axes
      and printer.gcode_move.gcode_position.z + 5 <= 220 %}
_MOVE_TO_CUT_PREPARE_POSITION
M400
RESTORE_GCODE_STATE MOVE=0 NAME=change_filament_after_z_move
{% endif %}""", "ifs.early_order")


# Сам эксперимент является отрицательным контролем при двух T на одной катушке.
MUTATIONS += (replace(EARLY_PARKING, name="ifs_cycle_early_same_spool",
                      check="ifs_no_change", expected="ifs.no_change_xy"),)


def mutate_config(cfg, mutation):
    # ConfigParser уже убрал начальные отступы. Проверяем число совпадений
    # и не допускаем незаметно неприменившуюся мутацию.
    script = cfg.get(mutation.section, "gcode", raw=True)
    cfg.set(mutation.section, "gcode", mutate_source(script, mutation))


def mutate_source(script, mutation):
    # Старый блок иногда содержит исправленное выражение внутри себя.
    # Повторное применение к уже изменённому шаблону недопустимо.
    if (mutation.fixed != mutation.faulty and mutation.fixed in mutation.faulty
            and mutation.faulty in script):
        raise ValueError(f"{mutation.name}: мутация уже применена")
    pattern = r"\n[ \t]*".join(re.escape(line) for line in mutation.fixed.split("\n"))
    matches = list(re.finditer(pattern, script))
    if len(matches) != mutation.occurrences:
        raise ValueError(f"{mutation.name}: ожидалось {mutation.occurrences} совпадений, "
                         f"найдено {len(matches)}")
    match = matches[mutation.index]
    changed = script[:match.start()] + mutation.faulty + script[match.end():]
    if changed == script:
        raise ValueError(f"{mutation.name}: код не изменён")
    return changed


class HistoricalTest(MatrixCase):
    def require(self, condition, code, detail):
        if not condition:
            raise ContractViolation(code, detail)

    def render_delayed(self, m, name):
        engine = m.host.objects["gcode_macro"]
        template = engine.load_template(m.host.section(m.config, "delayed_gcode " + name), "gcode")
        return [line.strip() for line in template.render().splitlines()
                if line.strip() and not line.lstrip().startswith(("#", ";"))]

    def run_contract(self, check, mutation=None):
        if mutation is None and check not in ("ifs_early_parking", "ifs_early_cycle"):
            m = self.macros()
        else:
            original = self.context.config

            def config(*args):
                tree, cfg, directory = original(*args)
                cfg = deepcopy(cfg)
                if check in ("ifs_early_parking", "ifs_early_cycle"):
                    mutate_config(cfg, EARLY_PARKING)
                if mutation is not None:
                    mutate_config(cfg, mutation)
                return tree, cfg, directory

            with patch.object(self.context, "config", config):
                m = self.macros()
        getattr(self, "check_" + check)(m)

    def runTest(self):
        # Один проход по конфигурации, независимое состояние каждого контракта.
        checks = ["md5_repeat", "md5_default", "movement", "mesh_retract", "mesh_offset",
                  "prepare_params", "mcu_force", "motion_limits", "stop_heaters",
                  "filament_sensor", "clear_default"]
        if self.profile.repo in ("z_ff5m", "z_ad5x"):
            checks.append("pause_timer")
        if self.profile.repo == "z_ad5x" and not self.screen:
            checks.extend(("ifs_parking", "ifs_early_parking", "ifs_cycle", "ifs_early_cycle", "ifs_no_change"))
        if self.profile.repo == "z_c5pro":
            checks.append("material")
            checks.extend(["sensor_index"] if self.screen else
                          ["heater_timer", "filament_reset"])
        for check in checks:
            self.run_contract(check)

    def check_ifs_cycle(self, m):
        from ifs_cycle_test import check_cycle
        check_cycle(self, m, early=False)

    def check_ifs_no_change(self, m):
        from ifs_cycle_test import check_cycle
        check_cycle(self, m, early=False, no_change_only=True)

    def check_ifs_early_cycle(self, m):
        from ifs_cycle_test import check_cycle
        check_cycle(self, m, early=True)

    def check_ifs_early_parking(self, m):
        self.check_ifs_parking(m)
        p = m.printer
        client = p["gcode_macro _CLIENT_VARIABLE"]
        external = ("M400", "G90", "G1", "SAVE_GCODE_STATE",
                    "RESTORE_GCODE_STATE", "RESPOND")
        boundaries = ("_SAVE_MOTION_LIMITS", "_MODIFY_END_CHANGE_FILAMENT_DATA",
                      "_CHANGE_FILAMENT")
        for mode in (0, 1, 2):
            m.variables["use_trash_on_print"] = mode
            p["print_stats"]["state"] = "printing"
            p["toolhead"]["homed_axes"] = "xyz"
            p["gcode_move"]["gcode_position"].update(x=100., y=100., z=5.)
            trace = m.host.execute("_A_CHANGE_FILAMENT CHANNEL=1",
                                   external=external, boundaries=boundaries)
            names = [name for _, name, _ in trace]
            self.require("_MOVE_TO_CUT_PREPARE_POSITION" in names,
                         "ifs.early_order", "Нет раннего подхода к резаку")
            park = names.index("_MOVE_TO_CUT_PREPARE_POSITION")
            commands = [line for _, _, line in trace]
            save = commands.index("SAVE_GCODE_STATE NAME=change_filament_after_z_move")
            self.require(save < park < names.index("_CHANGE_FILAMENT"),
                         "ifs.early_order", "Парковка не между сохранением Z и сменой")
            self.assertIn(f"G1 Y{client['min_y']} F30000", commands[park:])
            self.assertIn("G1 X20 F30000", commands[park:])
            # Не изменяем решение о восстановлении координат.
            restore = m.host.objects["gcode_macro _RESTORE_POSITION_AFTER_FILAMENT_CHANGE"].variables
            self.assertEqual((restore["restore_x"], restore["restore_y"], restore["restore_z"]),
                             (100., 100., 5.))
            for z, axes, state, restore_position in (
                    (216., "xyz", "printing", 1), (5., "xy", "printing", 1),
                    (5., "xyz", "paused", 1), (5., "xyz", "standby", 1),
                    (5., "xyz", "printing", 0)):
                p["gcode_move"]["gcode_position"]["z"] = z
                p["toolhead"]["homed_axes"] = axes
                p["print_stats"]["state"] = state
                commands = m.render("_A_CHANGE_FILAMENT", CHANNEL=1,
                                    RESTORE_POSITION=restore_position)
                self.require("_MOVE_TO_CUT_PREPARE_POSITION" not in commands,
                             "ifs.early_clearance",
                             f"Лишняя парковка: {z}, {axes}, {state}, {restore_position}")

    def check_ifs_parking(self, m):
        p = m.printer
        p["toolhead"].update(homed_axes="xyz", extruder="extruder")
        p["extruder"] = {"target": 210., "temperature": 210.}
        p["fan_generic fanM106"] = {"speed": 0.5}
        p["gcode_move"]["gcode_position"].update(x=100., y=100., z=5.)
        p["print_stats"].update(state="printing", info={"current_layer": 2})
        for mode in (0, 1, 2):
            m.variables["use_trash_on_print"] = mode
            for z, axes in ((5., "xyz"), (215., "xyz"), (216., "xyz"), (5., "xy")):
                p["toolhead"]["homed_axes"] = axes
                p["gcode_move"]["gcode_position"]["z"] = z
                commands = m.render("_A_CHANGE_FILAMENT", CHANNEL=1)
                moves = [c for c in commands if c.startswith("G1 Z")]
                allowed = "z" in axes and z <= 215.
                self.require(bool(moves) == allowed,
                             "ifs.z_lift" if allowed else "ifs.z_limit",
                             f"Неверный подъём Z: {z}, {axes}, {mode}")
                if allowed:
                    self.require(moves == [f"G1 Z{z + 5} F3000"], "ifs.z_lift",
                                 f"Неверная высота: {moves}")
                change = "_CHANGE_FILAMENT CHANNEL=1 RESTORE=1"
                self.assertIn(change, commands)
                save = commands.index("SAVE_GCODE_STATE NAME=change_filament")
                after = commands.index("SAVE_GCODE_STATE NAME=change_filament_after_z_move")
                self.assertLess(save, after)
                self.assertLess(after, commands.index(change))
                if allowed:
                    self.assertLess(save, commands.index(moves[0]))
                    self.assertLess(commands.index(moves[0]), after)
                self.assertTrue(any("VARIABLE=restore_x VALUE=100.0" in c for c in commands))
                self.assertTrue(any("VARIABLE=restore_z VALUE=" + str(z) in c for c in commands))
                expected = 0 if mode == 2 else 1
                self.assertTrue(any(c.startswith("_MODIFY_END_CHANGE_FILAMENT_DATA ")
                                    and c.endswith(f"RESTORE_POSITION={expected}") for c in commands))
            commands = m.render("_A_CHANGE_FILAMENT", CHANNEL=1, RESTORE_POSITION=0)
            self.assertFalse(any(c.startswith(("G1 ", "SAVE_GCODE_STATE ")) for c in commands))
            cut = m.render("_CUT_PRUTOK", FILAMENT_UNLOAD_BEFORE_CUTTING=20)
            self.require("_MOVE_TO_CUT_PREPARE_POSITION" in cut, "ifs.cut_prepare",
                         "Резка без подхода к резаку")
            prepare = cut.index("_MOVE_TO_CUT_PREPARE_POSITION")
            self.assertLess(cut.index("G1 E-20.0 F600.0"), prepare)
            self.assertTrue(any(c.startswith("G1 Y") for c in cut[prepare + 1:]))
            if mode == 0:
                before = "SAVE_GCODE_STATE NAME=cut_filament_after_x_move"
                after = "SAVE_GCODE_STATE NAME=cut_filament_after_y_move"
                self.require(before in cut and after in cut and
                             cut.index(before) < prepare < cut.index(after),
                             "ifs.cut_state", "Потеря промежуточных координат резки")
            else:
                self.assertFalse(any("SAVE_GCODE_STATE NAME=cut_filament_" in c for c in cut))
        # Проверяем готовый макрос подхода из разных частей стола.
        p["toolhead"]["homed_axes"] = "xyz"
        client = p["gcode_macro _CLIENT_VARIABLE"]
        for x in (10., client["max_x"] - 10.):
            for y in (10., client["max_y"] - 10.):
                p["gcode_move"]["gcode_position"].update(x=x, y=y, z=10.)
                parking = m.render("_MOVE_TO_CUT_PREPARE_POSITION")
                self.assertEqual(parking[-2:], [f"G1 Y{client['min_y']} F30000", "G1 X20 F30000"])
                self.assertEqual(parking[0], "_MOVE_TO_NEAREST_EDGE MOVE_SPEED=30000")
                edge = m.render("_MOVE_TO_NEAREST_EDGE")
                self.assertEqual(edge[0], "G90")
                self.assertTrue(any(c.startswith(("G1 X", "G1 Y")) for c in edge))

    def check_clear_default(self, m):
        p = m.printer
        m.variables.update(disable_priming=0, use_kamp=0)
        p["configfile"]["settings"]["virtual_sdcard"] = {"path": "/test/"}
        m.host.set_variable("_KAMP_Settings", "fast", "False")
        m.host.set_variable("_START_PRINT", "zbed_temp", "60.0")
        m.host.set_variable("_START_PRINT", "zextruder_temp", "210.0")
        p["virtual_sdcard"]["file_path"] = "test.gcode"
        for value in (None, "LINE_PURGE", "_CLEAR2"):
            if value is None:
                m.variables.pop("clear", None)
            else:
                m.variables["clear"] = value
            expected = value or "LINE_PURGE"
            if value == "_CLEAR2":
                p["configfile"]["settings"]["gcode_macro _clear2"] = {}
            self.require(m.render("_FIX_CLEAR") == [], "clear.fix",
                         "Штатный алгоритм не требует исправления")
            scan = 'ZEXCLUDE FAST=1 SCAN_FIRST=1 FILENAME="test.gcode"'
            commands = m.render("SDCARD_PRINT_FILE", FILENAME="test.gcode")
            self.require((scan in commands) == (expected == "LINE_PURGE"),
                         "clear.scan", "Неверное решение о сканировании файла")
            if self.screen:
                self.require((scan in m.render("M26", S=0)) == (expected == "LINE_PURGE"),
                             "clear.resume", "Неверное решение о сканировании M26")
            commands = m.render("_START_PRINT")
            self.require(expected in commands and not any("BUILT-IN METHOD" in c.upper() for c in commands),
                         "clear.start", "Неверный алгоритм очистки в START_PRINT")
            commands = m.render("GET_ZMOD_DATA")
            report = ("Алгоритм очистки линией: " if self.lang == "ru" else "Purge algorithm: ") + expected
            self.require(any(report in c for c in commands if c.startswith("RESPOND"))
                         and not any("built-in method" in c for c in commands),
                         "clear.report", "Неверное значение в GET_ZMOD_DATA")
        m.variables["clear"] = "missing_macro"
        self.require(m.render("_FIX_CLEAR") == ['SAVE_VARIABLE VARIABLE=clear VALUE="\\"LINE_PURGE\\""'],
                     "clear.invalid", "Не восстановлен несуществующий алгоритм")

    def check_md5_repeat(self, m):
        m.printer["virtual_sdcard"]["file_path"] = "3mf_print/model.gcode"
        m.variables.update(force_md5=1, check_md5=0)
        self.require("CHECK_MD5 DELETE=True" in m.render("_START_PRINT"),
                     "md5.repeat", "Повторная печать не проверяется")
        m.variables["check_md5"] = 1
        self.require("CHECK_MD5 DELETE=True" not in m.render("_START_PRINT"),
                     "md5.repeat", "Повторно проверен уже проверенный файл")

    def check_md5_default(self, m):
        self.require(m.render("_CHECK_START_PRINT", FILENAME="test.gcode") ==
                     ['RUN_SHELL_COMMAND CMD=check_start_print PARAMS="test.gcode"'],
                     "md5.start_params", "check_start_print получил лишний параметр")

    def check_movement(self, m):
        m.printer["gcode_move"]["gcode_position"].update(x=20., y=30., z=5.)
        m.printer["print_stats"]["state"] = "printing"
        commands = m.render("_CLIENT_LINEAR_MOVE", X=10)
        self.require(not any(c.startswith("G1 ") for c in commands),
                     "move.printing", "Команда движения во время печати")
        m.printer["print_stats"]["state"] = "paused"
        self.require(any(c.startswith("G1 ") for c in m.render("_CLIENT_LINEAR_MOVE", X=10)),
                     "move.paused", "Движение на паузе не разрешено")

    def check_mesh_retract(self, m):
        m.printer["gcode_macro _KAMP_Settings"]["fuzz_amount"] = 0
        m.printer["firmware_retraction"] = {}
        commands = m.render("_MESH_PROBE")
        self.require("G10" in commands and commands.index("G10") < commands.index("PROBE"),
                     "mesh.retract", "Нет ретракта до измерения")
        self.require("G11" in commands and commands.index("G11") > commands.index("PROBE"),
                     "mesh.unretract", "Нет возврата после измерения")
        del m.printer["firmware_retraction"]
        commands = m.render("_MESH_PROBE")
        self.require("G1 E-.5 F2100" in commands and "G1 E.5 F2100" in commands,
                     "mesh.manual", "Без firmware_retraction нужны G1 E")

    def check_mesh_offset(self, m):
        # Родной Klipper возвращает абсолютный Z; новый — относительный.
        m.variables['mesh_test'] = 2
        m.host.set_variable("_START_PRINT", "zbed_temp", "60.0")
        m.host.set_variable("_START_PRINT", "zextruder_temp", "210.0")
        responses = []
        m.host.dispatch.register_output_handler(responses.append)
        m.set_probe(-0.8)
        commands = m.render("_MESH_COMPARE")
        self.require("KAMP BED_TEMP=60.0 EXTRUDER_TEMP=210.0" in commands,
                     "mesh.fallback", "Нет перехода на KAMP")
        self.require(any("0.700" in line and "KAMP" in line for line in responses),
                     "mesh.delta", f"Неверное отклонение: {responses!r}")

    def check_material(self, m):
        p = m.printer
        p["extruder"] = {"target": 220.}
        p["extruder3"] = {"target": 150.}
        p["configfile"]["settings"].update(extruder={"min_extrude_temp": 170.},
                                            extruder3={"min_extrude_temp": 170.})
        commands = m.render("LOAD_MATERIAL", T=3, TRASH=1)
        self.require("_DISABLE_SENSOR" in commands and
                     commands.index("_DISABLE_SENSOR") < commands.index("_T_IN_ZCOLOR SLOT=4 NOCOLOR=1"),
                     "material.sensor", "Датчик должен отключаться до захвата головы")
        self.require("SET_GCODE_VARIABLE MACRO=LOAD_MATERIAL VARIABLE=initial_target_temp VALUE=150.0" in commands,
                     "material.target", "Сохраняется температура не выбранной головы")
        self.require(commands[-1] == "_LOAD_MATERIAL_SELECT T=3 TRASH=1",
                     "material.trash", "Потерян режим TRASH")
        cold = m.render("_LOAD_MATERIAL_SELECT", T=3, TRASH=1)
        self.require(any("_LOAD_MATERIAL_HEATUP TEMP=210 T=3 TRASH=1" in c for c in cold)
                     and not any(c.startswith("TEMPERATURE_WAIT") for c in cold),
                     "material.cold", "Холодная голова ошибочно считается нагретой")
        p["extruder3"]["target"] = 240.
        hot = m.render("_LOAD_MATERIAL_SELECT", T=3, TRASH=1)
        self.require("TEMPERATURE_WAIT SENSOR=extruder3 MINIMUM=240.0" in hot
                     and hot[-1] == "_LOAD_MATERIAL_ACTION T=3 TRASH=1",
                     "material.hot", "Ожидается температура выбранной головы")

    def check_pause_timer(self, m):
        for state in ("printing", "standby", "complete", "cancelled", "paused"):
            m.printer["print_stats"]["state"] = state
            commands = self.render_delayed(m, "_GOTO_PAUSE")
            motion = any(c.startswith("G1 ") or c == "_GOTO_TRASH" for c in commands)
            self.require(motion == (state == "paused"), "pause.timer",
                         f"Отложенное движение в состоянии {state}: {commands!r}")

    def check_heater_timer(self, m):
        p = m.printer
        m.variables["unused_extruders_off_time"] = 2
        for t in range(4):
            heater = "extruder" if t == 0 else f"extruder{t}"
            timer = f"turn_off_extruder_t{t}"
            for state, active, target, code, expected in (
                    ("printing", t, 150., "heater.active", False),
                    ("printing", (t + 1) % 4, 220., "heater.hot", False),
                    ("printing", (t + 1) % 4, 0., "heater.off", False),
                    ("paused", (t + 1) % 4, 150., "heater.paused", False),
                    ("printing", (t + 1) % 4, 150., "heater.idle", True)):
                p["print_stats"]["state"] = state
                p["zmod_color"]["active_tool_id"] = active
                p[heater] = {"target": target}
                commands = self.render_delayed(m, timer)
                self.require((f"M104 T{t} S0" in commands) == expected, code,
                             f"T{t}: состояние={state}, активный={active}, температура={target}")
        for macro in ("M104", "M109"):
            for state, target, duration in (("printing", 150, 120), ("printing", 0, 0),
                                             ("printing", 180, 0), ("paused", 150, 0)):
                p["print_stats"]["state"] = state
                commands = m.render(macro, T=2, S=target)
                self.require(f"UPDATE_DELAYED_GCODE ID=turn_off_extruder_t2 DURATION={duration}" in commands,
                             "heater.schedule", f"{macro}: {state}, {target}: {commands!r}")

        for macro in ("M104", "M109"):
            p["print_stats"]["state"] = "printing"
            for active in (-2, -1, 0, 1, 2, 3):
                p["zmod_color"]["active_tool_id"] = active
                for explicit in (None, 0, 1, 2, 3):
                    t = max(0, active) if explicit is None else explicit
                    for target, duration in ((150, 120), (0, 0), (210, 0)):
                        params = {"S": target}
                        if explicit is not None:
                            params["T"] = explicit
                        commands = m.render(macro, **params)
                        self.require(any(c.replace("=", "") == (f"{macro}.1 T{t} S{target}" if explicit is None
                                                                    else f"{macro}.1 S{target} T{t}")
                                         for c in commands),
                                     "heater.target", f"{macro}: {active}, {params}: {commands!r}")
                        self.require(f"UPDATE_DELAYED_GCODE ID=turn_off_extruder_t{t} DURATION={duration}" in commands,
                                     "heater.schedule", f"{macro}: {active}, {params}: {commands!r}")

        # rawparams сохраняет комментарий, в отличие от params.
        p["zmod_color"]["active_tool_id"] = 2
        for macro in ("M104", "M109"):
            for explicit in (None, 0, 3):
                params = {"S": 215}
                raw = "S215"
                if explicit is not None:
                    params["T"] = explicit
                    raw += f" T{explicit}"
                with patch.object(m.host.gcode.GCodeCommand, "get_raw_command_parameters",
                                  return_value=raw + " ;_WAIT_FOR_TEMP_ON_WIPE_TOWER"):
                    commands = m.render(macro, **params)
                t = 2 if explicit is None else explicit
                expected = f"{macro}.1 T{t} S215" if explicit is None else f"{macro}.1 S215 T{t}"
                self.require(any(c.split(";", 1)[0].strip() == expected for c in commands),
                             "heater.target", f"{macro}: комментарий: {commands!r}")


    def check_sensor_index(self, m):
        for tool in (-1, 0, 3, 4):
            m.printer["zmod_color"]["active_tool_id"] = tool
            commands = m.render("_ENABLE_SENSOR")
            enabled = any(c.startswith("_SET_FILAMENT_SENSOR") for c in commands)
            self.require(enabled == (0 <= tool < 4), "sensor.index",
                         f"Недопустимый индекс головы {tool}: {commands!r}")

    def check_mcu_force(self, m):
        for current in (0, 1):
            m.variables["klippernew"] = current
            for force, target in (("0", 1-current), ("native", 0), ("new", 1)):
                self.require(f'RUN_SHELL_COMMAND CMD=zmcu PARAMS="{target}"'
                             in m.render("UPDATE_MCU", FORCE=force),
                             "mcu.force", f"Неверный выбор прошивки FORCE={force}, klippernew={current}")

    def check_prepare_params(self, m):
        commands = m.render("_PREPARE_PRINT", FILENAME="test.gcode", BED_TEMP=65, PLATE=2)
        self.require("_USER_PREPARE_PRINT FILENAME=test.gcode BED_TEMP=65 PLATE=2" in commands,
                     "prepare.params", "Пользовательский хук потерял аргументы")
        m.printer["configfile"]["settings"]["virtual_sdcard"] = {"path": "/test/"}
        commands = m.render("_ZSDCARD_PRINT_FILE", FILENAME="test.gcode", PLATE=2)
        self.require("_PREPARE_PRINT FILENAME=test.gcode PLATE=2" in commands,
                     "prepare.sdcard", "Вход в печать потерял аргументы")

    def check_motion_limits(self, m):
        for name, value in (("zbed_temp", "60.0"), ("zextruder_temp", "210.0"), ("zforce_kamp", "True")):
            m.host.set_variable("_START_PRINT", name, value)
        commands = m.render("_START_PRINT")
        self.require("_SAVE_MOTION_LIMITS" in commands and "_RESTORE_MOTION_LIMITS" in commands
                     and commands.index("_SAVE_MOTION_LIMITS") < commands.index("_RESTORE_MOTION_LIMITS"),
                     "motion.restore", "START_PRINT не восстанавливает пользовательские лимиты")
        m.printer["toolhead"].update(max_velocity=400., max_accel=8500., square_corner_velocity=9.)
        m.host.execute("_SAVE_MOTION_LIMITS", external={"RESPOND"})
        m.printer["toolhead"].update(max_velocity=600., max_accel=20000., square_corner_velocity=5.)
        trace = m.host.execute("_RESTORE_MOTION_LIMITS", external={"RESPOND", "SET_VELOCITY_LIMIT"})
        self.require(any(line == "SET_VELOCITY_LIMIT VELOCITY=400.0 ACCEL=8500.0 SQUARE_CORNER_VELOCITY=9.0"
                         for _, _, line in trace),
                     "motion.values", "Восстанавливаются не значения пользователя")
        self.require(m.host.objects["gcode_macro _RESTORE_MOTION_LIMITS"].variables["saved"] == 0,
                     "motion.reset", "Не сброшен признак сохранения")

    def check_filament_reset(self, m):
        commands = m.render("START_PRINT", BED_TEMP=60, EXTRUDER_TEMP=210)
        self.require("SET_GCODE_VARIABLE MACRO=_WAIT_E_VARS VARIABLE=not_pause VALUE=False" in commands,
                     "filament.reset", "Старый флаг паузы остался перед новой печатью")
        for t in range(4):
            self.require(f"SET_GCODE_VARIABLE MACRO=_WAIT_E_VARS VARIABLE=start_e{t} VALUE=0.0" in commands,
                         "filament.position", f"Осталась позиция E{t}")

    def check_stop_heaters(self, m):
        commands = m.render("_STOP")
        self.require("TURN_OFF_HEATERS" in commands and "M140 S0" in commands and "M104 S0 T0" in commands,
                     "stop.heaters", "Не отключены все нагреватели")

    def check_filament_sensor(self, m):
        m.printer["configfile"]["settings"]["extruder"] = {"max_extrude_only_velocity": 10.}
        commands = m.render("LOAD_FILAMENT", EXTRUDER_TEMP=210, EXTRUDE_LEN=20)
        move = next(c for c in commands if c.startswith("G1 E"))
        self.require("_DISABLE_SENSOR" in commands and "_ENABLE_SENSOR" in commands
                     and commands.index("_DISABLE_SENSOR") < commands.index(move) < commands.index("_ENABLE_SENSOR"),
                     "filament.sensor", "Датчик не восстановлен после подачи")
