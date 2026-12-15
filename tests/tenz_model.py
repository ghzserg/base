"""Реальный драйвер тензодатчика AD5X, граница обмена с платой."""
from types import SimpleNamespace
from unittest.mock import patch

from harness import load_module
from module_registry_test import declared_commands, selected_mod_source


class TenzModel:
    def __init__(self, m, tree, directory, new, clock, weights=()):
        host, cfg = m.host, m.config
        source = selected_mod_source(tree, directory, new, "zmod_tenz")
        module = load_module(source.parent, source.name)
        self.clock = clock
        self.commands = []
        self.weights = list(weights)
        self.default_weight = 0.
        factories = {}
        # Настоящий zmod_tenz.load_config регистрирует фабрику датчика.
        # Реальный temperature_sensor создаёт датчик по sensor_type из cfg.
        host.objects["heaters"] = SimpleNamespace(
            add_sensor_factory=lambda name, factory: factories.__setitem__(name, factory),
            setup_sensor=lambda config: factories[config.get("sensor_type")](config),
            register_sensor=lambda config, sensor: None)
        module.load_config(host.section(cfg, "zmod_tenz"))
        sensor_module = load_module(directory, "extras/temperature_sensor.py")
        with patch.object(module.threading.Thread, "start", return_value=None):
            sensor = sensor_module.load_config_prefix(
                host.section(cfg, "temperature_sensor weightValue"))
        host.objects["temperature_sensor weightValue"] = self.sensor = sensor
        self.driver = sensor.sensor
        host.objects["zmod_tenz"] = self.driver
        assert not self.driver.sensor_thread.is_alive()
        self.driver.send_command_and_wait = self.exchange
        commands, dynamic = declared_commands(source)
        missing = commands - host.dispatch.ready_gcode_handlers.keys()
        if missing or dynamic:
            raise AssertionError(f"Регистрация zmod_tenz: отсутствуют {sorted(missing)}, динамических {dynamic}")

    def feed_weight(self, weight):
        # Настоящий путь публикации измерения в temperature_sensor.
        mcu = SimpleNamespace(estimated_print_time=lambda eventtime: eventtime)
        self.driver._push_temp_to_klipper(mcu, float(weight))
        self.clock.advance(self.clock.now)

    def exchange(self, command, timeout=5.0):
        self.commands.append(command)
        if command == "H1":
            weight = self.weights.pop(0) if self.weights else self.default_weight
            self.feed_weight(weight)
        return command + " ok"
