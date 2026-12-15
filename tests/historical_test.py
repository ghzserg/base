"""Регрессии по реальным исправлениям Z-Mod и критическим контрактам."""
from copy import deepcopy
from dataclasses import dataclass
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
    Mutation("md5_default_delete", "base#43 / 2dd130d", "md5_default",
             "AD5M-switch", False, "gcode_macro CHECK_MD5",
             '{% set delete = params.DELETE|default("False")|string %}',
             "{% if 'DELETE' in params %}{% set delete = params.DELETE|default(\"False\")|string %}{% endif %}",
             "md5.default"),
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
    Mutation("md5_cancel", "искусственная", "md5_cancel",
             "AD5M-switch", False, "gcode_macro _FINAL_CHECK_MD5",
             "CANCEL_PRINT\n_FINAL_STOP_MD5", "# CANCEL_PRINT\n_FINAL_STOP_MD5",
             "md5.cancel", 5),
    Mutation("filament_sensor_restore", "искусственная", "filament_sensor",
             "AD5M-switch", False, "gcode_macro LOAD_FILAMENT",
             "_ENABLE_SENSOR", "# _ENABLE_SENSOR", "filament.sensor"),
)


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
        getattr(self, "check_" + check)(m)

    def runTest(self):
        # Один проход по конфигурации, независимое состояние каждого контракта.
        checks = ["md5_default", "movement", "mesh_retract", "mesh_offset",
                  "prepare_params", "mcu_force", "motion_limits", "stop_heaters",
                  "md5_cancel", "filament_sensor", "clear_default"]
        if self.profile.repo in ("z_ff5m", "z_ad5x"):
            checks.append("pause_timer")
        if self.profile.repo == "z_c5pro":
            checks.append("material")
            checks.extend(["sensor_index"] if self.screen else
                          ["heater_timer", "filament_reset"])
        for check in checks:
            self.run_contract(check)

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

    def check_md5_default(self, m):
        self.require('RUN_SHELL_COMMAND CMD=check_md5 PARAMS="test.gcode False"'
                     in m.render("CHECK_MD5", FILENAME="test.gcode"),
                     "md5.default", "Без DELETE файл не удаляется")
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

    def check_md5_cancel(self, m):
        for code in (0, 1, 2, 6, 7):
            m.variables["check_md5"] = code
            commands = m.render("_FINAL_CHECK_MD5", FILENAME="test.gcode")
            self.require("CANCEL_PRINT" in commands and "_FINAL_STOP_MD5" in commands
                         and commands.index("CANCEL_PRINT") < commands.index("_FINAL_STOP_MD5"),
                         "md5.cancel", f"Ошибка MD5 {code} не отменяет печать")
        for code in (3, 4, 5, 8):
            m.variables["check_md5"] = code
            self.require("CANCEL_PRINT" not in m.render("_FINAL_CHECK_MD5", FILENAME="test.gcode"),
                         "md5.accept", f"Допустимый результат {code} отменяет печать")

    def check_filament_sensor(self, m):
        m.printer["configfile"]["settings"]["extruder"] = {"max_extrude_only_velocity": 10.}
        commands = m.render("LOAD_FILAMENT", EXTRUDER_TEMP=210, EXTRUDE_LEN=20)
        move = next(c for c in commands if c.startswith("G1 E"))
        self.require("_DISABLE_SENSOR" in commands and "_ENABLE_SENSOR" in commands
                     and commands.index("_DISABLE_SENSOR") < commands.index(move) < commands.index("_ENABLE_SENSOR"),
                     "filament.sensor", "Датчик не восстановлен после подачи")
