"""Исключение объектов и очередь PWM на всех профилях."""
import ast
import importlib
import math
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from harness import MatrixCase, load_module
from historical_test import ContractViolation, mutate_source
from printer_boot import PrinterClock


class ExcludedFansTest(MatrixCase):
    SCENARIOS = tuple((name, {}) for name in (
        "same_speed", "alternating", "stop", "periodic_alternating",
        "periodic_stop", "empty_alternating", "empty_stop", "normal"))

    @property
    def expected_contract(self):
        if not self.new and self.scenario in (
                "alternating", "stop", "periodic_alternating",
                "periodic_stop", "empty_alternating", "empty_stop"):
            return "fans.queue"
        return None

    def runTest(self, mutation=None):
        _, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        m = self.macros()
        host = m.host
        clock = PrinterClock()
        clock.bind(host.reactor)
        dispatch = host.dispatch
        # Используем реальный метод ToolHead без импорта C-helper и MCU.
        source = directory / "toolhead.py"
        tree = ast.parse(source.read_text(), filename=str(source))
        toolhead_class = next(node for node in tree.body
                              if isinstance(node, ast.ClassDef) and node.name == "ToolHead")
        methods = [node for node in toolhead_class.body
                   if isinstance(node, ast.FunctionDef)
                   and node.name in ("register_lookahead_callback", "register_flush_callback")]
        namespace = {}
        exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), "exec"), namespace)

        position = [20., 20., 5., 0.]
        moves = []
        last_move = None
        print_time = 0.
        buffer_start = .5 if self.new else .25
        pwm = {}
        mcu = SimpleNamespace(is_fileoutput=lambda: False,
                              estimated_print_time=lambda eventtime: eventtime,
                              min_schedule_time=lambda: .100)
        flush_callbacks = []
        fan_flush_callbacks = []
        requested_flush = []
        host.objects["motion_queuing"] = SimpleNamespace(
            register_flush_callback=flush_callbacks.append,
            note_mcu_movequeue_activity=lambda *args, **kwargs: None,
        )

        def physical_move(newpos, speed):
            nonlocal last_move
            position[:] = newpos
            last_move = SimpleNamespace(timing_callbacks=[])
            moves.append(last_move)

        def get_last_move_time():
            nonlocal print_time
            # При пустом lookahead Klipper не откатывает print_time назад.
            print_time = max(print_time, clock.now + buffer_start)
            return print_time

        toolhead = SimpleNamespace(
            lookahead=SimpleNamespace(get_last=lambda: last_move),
            get_last_move_time=get_last_move_time,
            get_extruder=lambda: SimpleNamespace(get_name=lambda: "extruder"),
            get_position=lambda: list(position), move=physical_move,
            get_status=lambda _: m.printer["toolhead"],
        )
        # Klipper 11 использует move_queue, более новые — lookahead.
        toolhead.move_queue = toolhead.lookahead
        toolhead.register_lookahead_callback = (
            namespace["register_lookahead_callback"].__get__(toolhead))
        if "register_flush_callback" in namespace:
            toolhead.flush_callbacks = fan_flush_callbacks
            toolhead.register_flush_callback = namespace["register_flush_callback"].__get__(toolhead)
            toolhead.note_mcu_movequeue_activity = requested_flush.append

        def set_transform(transform, force=False):
            previous = gcode_move.transform
            gcode_move.transform = transform
            return previous

        gcode_move = SimpleNamespace(transform=toolhead, set_move_transform=set_transform,
                                     reset_last_position=lambda: None,
                                     get_status=lambda _: m.printer["gcode_move"])
        host.objects.update(toolhead=toolhead, gcode_move=gcode_move,
                            tuning_tower=SimpleNamespace(is_active=lambda: False))

        def setup_pin(kind, pin):
            self.assertIn(kind, ("pwm", "digital_out"))
            events = pwm.setdefault(pin, [])
            return SimpleNamespace(
                setup_max_duration=lambda *_: None, setup_cycle_time=lambda *_: None,
                setup_start_value=lambda *_: None, get_mcu=lambda: mcu,
                set_pwm=lambda when, value: events.append((when, value)),
                set_digital=lambda when, value: events.append((when, value)),
            )

        host.objects["pins"] = SimpleNamespace(setup_pin=setup_pin)
        # Отдельный пакет для каждой реализации: относительные импорты fan.py
        # и fan_generic.py должны загружать именно установленный Klipper.
        package = ModuleType("test_excluded_fans")
        package.__path__ = [str(directory / "extras")]
        # Klipper 14 импортирует LCD для шаблонов; SPEED не использует LCD.
        # Подменяем только эту границу, не GCodeRequestQueue.
        display = ModuleType(package.__name__ + ".display")
        display.display = SimpleNamespace()
        host.objects["template_evaluator"] = SimpleNamespace()
        with (tempfile.TemporaryDirectory(dir=self.context.work) as path,
              patch.dict(sys.modules, {package.__name__: package,
                                       display.__name__: display})):
            if mutation:
                source = directory / "extras" / mutation.section
                (Path(path) / source.name).write_text(mutate_source(source.read_text(), mutation))
                package.__path__.insert(0, path)
            generic = importlib.import_module(package.__name__ + ".fan_generic")
            secondary = 3 if self.profile.repo == "z_c5pro" else 2
            # Проверяем реальную маршрутизацию M106 в конфигурации модели.
            names = ["fanM106"]
            if any(line.startswith("SET_FAN_SPEED FAN=chamber_fan ")
                   for line in m.render("M106", P=secondary, S=100)):
                names.append("chamber_fan")
            fans = {}
            for section in m.config.sections():
                if section.startswith("fan_generic "):
                    name = section.split()[1]
                    fans[name] = generic.load_config_prefix(host.section(m.config, section))
                    host.objects[section] = fans[name]
            self.assertTrue(all(name in fans for name in names))
            exclude = load_module(directory, "extras/exclude_object.py").load_config(
                host.section(m.config, "exclude_object"))
            host.objects["exclude_object"] = exclude
            for callback in host.handlers["klippy:connect"]:
                owner = callback.__self__
                if (owner is exclude or getattr(owner, "alias", None) == "SET_FAN_SPEED"
                        or any(owner is getattr(fan.fan, "gcrq", None)
                               for fan in fans.values())):
                    callback()
            dispatch._handle_ready()
            run = dispatch.run_script_from_command

            def drain(final=True):
                nonlocal last_move
                when = toolhead.get_last_move_time()
                for move in moves:
                    for callback in move.timing_callbacks:
                        callback(when)
                    move.timing_callbacks.clear()
                last_move = None
                # Реальная очередь Klipper 14 получает уведомление о flush
                # и сама объединяет запросы, включая повтор после kick-start.
                horizon = when + 1. if final else clock.now + .4
                for callback in flush_callbacks:
                    callback(horizon, horizon)
                if requested_flush:
                    requested_flush.clear()
                    for callback in fan_flush_callbacks:
                        callback(horizon)
                return when

            def set_fans(speed, other_speed):
                run(f"M106 P0 S{speed}")
                if "chamber_fan" in names:
                    run(f"M106 P{secondary} S{other_speed}")

            set_fans(100, 100)
            drain()
            clock.pause(clock.now + 1.)
            if self.scenario == "normal":
                # Раздельные команды после реальных движений не должны
                # объединяться, если интервал позволяет их выполнить.
                previous = {name: 0. for name in names}
                for i, speed in enumerate((64, 192, 100, 0)):
                    gcode_move.transform.move([21. + i, 20., 5., i + 1.], 40.)
                    other = 255 - speed if speed else 0
                    set_fans(speed, other)
                    drain()
                    for name, value in zip(names, (speed / 255., other / 255.)):
                        fan = fans[name].fan
                        events = pwm[m.config.get("fan_generic " + name, "pin")]
                        when, last_value = events[-1]
                        self.assertGreater(when, previous[name])
                        previous[name] = when
                        self.assertAlmostEqual(last_value, value * fan.max_power)
                        self.assertAlmostEqual(fan.get_status(clock.now)["speed"],
                                               value * fan.max_power)
                    clock.pause(clock.now + .5)
                self.assertEqual(len(moves), 4)
                return
            run("EXCLUDE_OBJECT_DEFINE NAME=KEEP\nEXCLUDE_OBJECT_DEFINE NAME=SKIP\n"
                "EXCLUDE_OBJECT NAME=SKIP\nEXCLUDE_OBJECT_START NAME=KEEP")
            for i in range(5):
                gcode_move.transform.move([21. + i, 20., 5., i + 1.], 40.)
            self.assertEqual(exclude.initial_extrusion_moves, 0)
            run("EXCLUDE_OBJECT_END NAME=KEEP\nEXCLUDE_OBJECT_START NAME=SKIP")
            before = len(moves)
            periodic = self.scenario.startswith(("periodic_", "empty_"))
            start = clock.now
            next_flush = start + .1
            peak_callbacks = 0
            if self.scenario.startswith("empty_"):
                drain(final=False)
                self.assertIsNone(last_move)
            counts = {name: len(pwm[m.config.get("fan_generic " + name, "pin")])
                      for name in names}
            for i in range(2000):
                speed = 64 if self.scenario == "same_speed" or i % 2 == 0 else 192
                set_fans(speed, 255 - speed)
                gcode_move.transform.move([30. + i % 2, 20., 5., 6. + i], 40.)
                clock.pause(clock.now + .001)
                if periodic and clock.now >= next_flush:
                    peak_callbacks = max(peak_callbacks, sum(len(move.timing_callbacks) for move in moves))
                    drain(final=False)
                    next_flush = clock.now + .2
            self.assertEqual(len(moves), before, "Движения исключённого объекта выполнены")
            queued = max(peak_callbacks, sum(len(move.timing_callbacks) for move in moves))
            elapsed = clock.now - start
            if self.scenario.endswith("stop"):
                # Реальный макрос выключения вентиляторов и событие сброса SD.
                # Полная цепочка CANCEL_PRINT проверяется группой execution.
                if "chamber_fan" in fans:
                    run("_STOP_FAN")
                else:
                    run("M107 P0")
                host.send_event("virtual_sdcard:reset_file")
                expected = (0., 0.)
            else:
                run("EXCLUDE_OBJECT_END NAME=SKIP\nEXCLUDE_OBJECT_START NAME=KEEP")
                gcode_move.transform.move([40., 20., 5., 2006.], 40.)
                expected = (speed / 255., (255 - speed) / 255.)
            when = drain()
            # В периодическом режиме PWM может реально меняться во время
            # чтения файла; ограничиваем очередь темпом устройства, а не шестью
            # обновлениями на весь интервал. Два PWM допускают kick-start.
            limit = 6 + 2 * math.ceil((elapsed + buffer_start) / .1) if periodic else 6
            violations = []
            for name, value in zip(names, expected):
                fan = fans[name].fan
                events = pwm[m.config.get("fan_generic " + name, "pin")][counts[name]:]
                delay = max((time - when for time, _ in events), default=0.)
                pending = len(fan.gcrq.rqueue) if hasattr(fan, "gcrq") else len(
                    getattr(fan, "command_queue", ()))
                print(f"{name}: callbacks={queued}, PWM={len(events)}, pending={pending}, "
                      f"delay={delay:.3f}s, input={elapsed:.3f}s, limit={limit}", flush=True)
                # XFAIL не скрывает неверную итоговую скорость или отсутствие PWM.
                if not pending or not self.new:
                    self.assertAlmostEqual(fan.get_status(clock.now)["speed"],
                                           value * fan.max_power)
                    pin_events = pwm[m.config.get("fan_generic " + name, "pin")]
                    self.assertAlmostEqual(pin_events[-1][1], value * fan.max_power)
                if pending or len(events) > limit or delay > 1.:
                    violations.append(f"{name}: PWM={len(events)}, pending={pending}, "
                                      f"delay={delay:.3f}s")
            if violations:
                raise ContractViolation("fans.queue", "; ".join(violations))
