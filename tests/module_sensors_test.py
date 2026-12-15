"""Датчики AD5X с реальными модулями и виртуальным оборудованием."""
import importlib
import json
import logging
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from harness import DEPS, MatrixCase, load_module
from historical_test import ContractViolation, Mutation, mutate_source
from printer_boot import PrinterClock, load_persistent_state, seed_variables


PYTHON_MUTATIONS = (
    Mutation("ifs_wait_equal_temp", "zmod#895", "ifs_temperature", "AD5X", False,
             "zmod_ifs.py", "if temp < int(config['temp']) and bypass_temperature_check == 0:",
             "if temp <= int(config['temp']) and bypass_temperature_check == 0:", "ifs.temperature_equal"),
    Mutation("ifs_wait_missing", "zmod#895", "ifs_temperature", "AD5X", False,
             "zmod_ifs.py", "if temp < int(config['temp']) and bypass_temperature_check == 0:",
             "if False:", "ifs.temperature_wait"),
    Mutation("ifs_wait_bypass", "zmod#895", "ifs_temperature", "AD5X", False,
             "zmod_ifs.py", "if temp < int(config['temp']) and bypass_temperature_check == 0:",
             "if temp < int(config['temp']):", "ifs.temperature_bypass"),
    Mutation("ifs_status_before_f13", "z_ad5x#12 / dbd1e8c", "ifs", "AD5X", False,
             "zmod_ifs.py", "self.lastResponseRaw = ''", "self.LastResponseRaw = ''",
             "ifs.boot_status"),
    Mutation("ifs_switch_threshold", "искусственная / ADC", "ifs", "AD5X", False,
             "zmod_ifs_switch_sensor.py", "value >= 0.72", "value > 0.72", "ifs.adc_threshold"),
    Mutation("ifs_motion_threshold", "искусственная / RunoutHelper", "ifs", "AD5X", False,
             "zmod_ifs_motion_sensor.py", "extruder_pos < self.filament_runout_pos)",
             "extruder_pos <= self.filament_runout_pos)", "ifs.motion_threshold",
             occurrences=2, index=1),
    Mutation("tenz_stale_reply", "искусственная / UART", "tenz", "AD5X", False,
             "zmod_tenz.py", "if command_id == self._ret_command_id:",
             "if self._ret_command_id:", "tenz.stale_reply"),
    Mutation("tenz_repeated_pause", "контракт подавления повторной паузы", "tenz", "AD5X", False,
             "zmod_tenz.py", "self.zcontrol = 0   # сразу", "self.zcontrol = 1   # сразу",
             "tenz.pause_once"),
)


class ModuleSensorsTest(MatrixCase):
    def runTest(self):
        if self.profile.repo != "z_ad5x" or self.screen:
            self.skipTest("Датчики IFS и тензодатчик проверяются на AD5X без родного экрана")
        for check in ("ifs", "tenz", "ifs_temperature"):
            self.run_contract(check)

    def run_contract(self, check, mutation=None):
        tree, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        m = self.macros()
        host = m.host
        clock = PrinterClock()
        clock.bind(host.reactor)
        host.objects["webhooks"] = SimpleNamespace(register_endpoint=lambda *args: None)
        pause = load_module(directory, "extras/pause_resume.py").load_config(
            host.section(m.config, "pause_resume"))
        host.objects["pause_resume"] = pause
        mod_dir = DEPS / "z_ad5x/.shell" if self.new else directory / "extras"
        package = ModuleType("test_ad5x_sensors")
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            work = Path(path)
            variables = work / "variables.cfg"
            seed_variables(tree, variables, {})
            host.objects["virtual_sdcard"] = SimpleNamespace(sdcard_dirname=str(work),
                                                            is_active=lambda: False)
            load_persistent_state(m, tree, directory, variables, self.new)
            package.__path__ = [str(mod_dir), str(directory / "extras")]
            if mutation:
                source = (mod_dir / mutation.section).read_text()
                (work / mutation.section).write_text(mutate_source(source, mutation))
                package.__path__.insert(0, str(work))
            sys.modules[package.__name__] = package
            try:
                getattr(self, "check_" + check)(m, clock, pause, package.__name__, work)
            finally:
                for name in tuple(sys.modules):
                    if name == package.__name__ or name.startswith(package.__name__ + "."):
                        sys.modules.pop(name, None)

    def check_ifs(self, m, clock, pause, package, work):
        host = m.host
        dispatch = host.dispatch
        calls = []
        adc = SimpleNamespace(get_last_value=lambda: (10., 0.8))
        extrusion = SimpleNamespace(position=0.)
        host.objects["query_adc"] = SimpleNamespace(adc={"temperature_sensor filamentValue": adc})
        host.objects["idle_timeout"] = SimpleNamespace(get_status=lambda _: {"state": "Printing"})
        host.objects["extruder"] = SimpleNamespace(find_past_position=lambda _: extrusion.position)
        host.objects["mcu"] = SimpleNamespace(estimated_print_time=lambda eventtime: eventtime)
        host.objects["zmod_color"] = SimpleNamespace(get_display=lambda: False)
        ifs_module = importlib.import_module(package + ".zmod_ifs")
        config_file = work / "Adventurer5M.json"
        config_file.write_text('{"general": {}, "FFMInfo": {"channel": 1}}')
        with patch.object(ifs_module, "FFCONFIG", str(config_file)):
            ifs = ifs_module.load_config(host.section(m.config, "zmod_ifs"))
        host.objects["zmod_ifs"] = ifs
        try:
            status = ifs.get_status(clock.now)
        except AttributeError as error:
            if error.name != "lastResponseRaw":
                raise
            raise ContractViolation("ifs.boot_status", "Статус IFS недоступен до первого кадра F13") from error
        self.assertEqual(status["RawData"], "")
        self.assertFalse(status["available"])
        # Входом служат кадры IFS и показания ADC. Опрос UART в отдельном
        # потоке заменён внешним источником кадров.
        host.handlers["klippy:ready"].remove(ifs._handle_ready)
        modules = ("zmod_ifs_switch_sensor", "zmod_ifs_motion_sensor")
        switch, motion = [
            importlib.import_module(package + "." + name).load_config_prefix(
                host.section(m.config, name + " " + sensor))
            for name, sensor in zip(modules, ("head_switch_sensor", "ifs_motion_sensor"))
        ]
        for name in ("SAVE_GCODE_STATE", "ANALOG_PRUTOK", "M400", "IFS_MOTION"):
            if name in dispatch.ready_gcode_handlers:
                dispatch.register_command(name, None)
            dispatch.register_command(name, lambda gcmd: calls.append(gcmd.get_command()))
        for callback in host.handlers["klippy:connect"]:
            if callback.__self__ is pause or getattr(callback.__self__, "alias", None) == "SET_FILAMENT_SENSOR":
                callback()
        host.send_event("klippy:ready")

        clock.advance(2.5)
        adc.get_last_value = lambda: (10., 0.72)
        clock.advance(3.)
        if not switch.get_status(clock.now)["filament_detected"] or pause.is_paused:
            raise ContractViolation("ifs.adc_threshold", "При ADC 0.72 пруток должен считаться установленным")
        dispatch.run_script("SET_FILAMENT_SENSOR SENSOR=head_switch_sensor ENABLE=0")
        dispatch.run_script("ZLOAD_VARIABLE")
        self.assertEqual(host.objects["save_variables"].allVariables["head_switch_sensor"], 0)
        adc.get_last_value = lambda: (10., 0.5)
        clock.advance(3.5)
        self.assertEqual(switch.get_status(clock.now), {"filament_detected": False, "enabled": False})
        self.assertFalse(pause.is_paused)

        def disconnected():
            raise OSError("ADC недоступен")

        adc.get_last_value = disconnected
        dispatch.run_script("SET_FILAMENT_SENSOR SENSOR=head_switch_sensor ENABLE=1")
        clock.advance(4.)
        self.assertTrue(switch.get_status(clock.now)["filament_detected"])
        self.assertFalse(pause.is_paused)
        adc.get_last_value = lambda: (10., 0.5)
        clock.advance(4.5)
        self.assertTrue(pause.is_paused)
        self.assertEqual(calls.count("ANALOG_PRUTOK"), 1)
        clock.advance(8.)
        self.assertEqual(calls.count("ANALOG_PRUTOK"), 1)

        raw = (f"FFS_state: {ifs_module.FFS_STATUS_READY} silk_state: 10 chan: 2 "
               "ffs_channels_insert: 8 stall_state: 2 channel_count: 4")
        ifs.set_cur_port(2)
        ifs.ifs_data.update_from_string(raw)
        self.assertTrue(ifs.get_ifs_sensor(0))
        host.send_event("idle_timeout:printing", clock.now)
        extrusion.position = 5.
        clock.advance(8.)
        threshold = motion.filament_runout_pos
        self.assertEqual(threshold, 5. + motion.detection_length)
        ifs.set_cur_port(1)
        ifs.ifs_data.update_from_string(raw)
        self.assertFalse(ifs.get_ifs_sensor(0))
        extrusion.position = threshold - 0.1
        clock.advance(8.25)
        self.assertTrue(motion.get_status(clock.now)["filament_detected"])
        self.assertEqual(calls.count("IFS_MOTION"), 0)
        extrusion.position = threshold
        clock.advance(8.5)
        if motion.get_status(clock.now)["filament_detected"] or calls.count("IFS_MOTION") != 1:
            raise ContractViolation("ifs.motion_threshold", "Исчерпан ход экструзии без движения IFS")
        host.send_event("idle_timeout:ready", clock.now)
        clock.advance(10.)
        self.assertEqual(calls.count("IFS_MOTION"), 1)

    def check_ifs_temperature(self, m, clock, pause, package, work):
        host = m.host
        dispatch = host.dispatch
        host.objects["zmod_color"] = SimpleNamespace(get_display=lambda: False)
        module = importlib.import_module(package + ".zmod_ifs")
        config_file = work / "Adventurer5M.json"
        config_file.write_text('{"general": {}, "FFMInfo": {"channel": 1, "ffmType1": "PLA"}}')
        filament = work / "filament.json"
        with patch.object(module, "FFCONFIG", str(config_file)), \
                patch.object(module, "TYPECONFIG", str(filament)):
            ifs = module.load_config(host.section(m.config, "zmod_ifs"))
            host.objects["zmod_ifs"] = ifs
            ifs.ifs = True
            ifs.get_extruder_sensor = lambda: True
            calls = []
            dispatch._handle_ready()
            for configured, current, bypass, expected, contract in (
                    (220, 210, 0, True, "ifs.temperature_wait"),
                    (210, 210, 0, False, "ifs.temperature_equal"),
                    (210, 220, 0, False, "ifs.temperature_equal"),
                    (220, 210, 1, False, "ifs.temperature_bypass")):
                filament.write_text(json.dumps({
                    "default": module.DEFAULT_FILAMENT_SETTINGS.copy(),
                    **{name: {"temp": configured if name == "PLA" else value}
                       for name, value in ifs.temp_defaults.items()}}))
                calls.clear()
                with patch.object(dispatch, "run_script_from_command", side_effect=calls.append):
                    dispatch.run_script(f"IFS_REMOVE_CURRENT_PRUTOK TEMP={current} BYPASS_TEMPERATURE_CHECK={bypass}")
                wanted = ([f"M104 S{configured}",
                           f"TEMPERATURE_WAIT SENSOR=extruder MINIMUM={configured-2} MAXIMUM={configured+4}"]
                          if expected else [])
                if calls[:-1] != wanted:
                    raise ContractViolation(contract, f"Неверная последовательность нагрева: {calls}")
                self.assertEqual(calls[-1], "IFS_REMOVE_PRUTOK PRUTOK=1 FORCE=0 NEED_TRASH=0")

    def check_tenz(self, m, clock, pause, package, _work):
        host = m.host
        dispatch = host.dispatch
        module = importlib.import_module(package + ".zmod_tenz")
        # Поток UART не нужен для проверки обмена и защитных переходов.
        with patch.object(module.threading.Thread, "start"):
            tenz = module.zmod_tenz(host.section(m.config, "temperature_sensor weightValue"))
        self.addCleanup(tenz.close)
        for name in ("SAVE_GCODE_STATE", "M400"):
            dispatch.register_command(name, lambda _: None)
        host.send_event("klippy:ready")
        tenz._ret_command_id = 1
        tenz._ret_command_data = "1.25 g"
        self.assertEqual(tenz.send_command_and_wait("H7"), "1.25 g")
        with self.assertLogs(level=logging.WARNING) as log:
            if tenz.send_command_and_wait("H1", timeout=0.4) is not None:
                raise ContractViolation("tenz.stale_reply", "Просроченный ответ H7 принят за ответ H1")
        self.assertEqual([record.getMessage() for record in log.records],
                         ["Timeout waiting for command H1 N2 response"])
        self.assertEqual(tenz.get_command(), "H1#2")
        tenz._ret_command_id = 3
        tenz._ret_command_data = "0.5 g"
        self.assertEqual(tenz.send_command_and_wait("H7"), "0.5 g")
        position = [0., 0., 10.]
        host.objects["toolhead"] = SimpleNamespace(get_position=lambda: position)
        shutdowns = []
        host.invoke_async_shutdown = lambda *args: shutdowns.append(args)
        dispatch.run_script("ZCONTROL_Z Z=10\nZCONTROL_AUTO\nZCONTROL_ON")
        tenz._zcontrol(1500.)
        if tenz.zcontrol != 0:
            raise ContractViolation("tenz.pause_once", "До получения следующего кадра должна быть снята защита повтора")
        clock.advance(clock.now)
        self.assertTrue(pause.is_paused)
        self.assertEqual(shutdowns, [])
        position[2] = 9.99
        dispatch.run_script("ZCONTROL_ON")
        tenz._zcontrol(1500.)
        self.assertTrue(tenz.stop_thread)
        self.assertEqual(len(shutdowns), 1)
        self.assertIn("FIRMWARE_RESTART", shutdowns[0][0])
