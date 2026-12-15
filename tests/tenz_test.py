"""Обнуление тензодатчика, повторные попытки и ошибка AD5X."""
from types import SimpleNamespace

from harness import MatrixCase
from printer_boot import PrinterClock
from tenz_model import TenzModel


class TenzTest(MatrixCase):
    SCENARIOS = (("first", {}), ("retry", {}), ("zero", {}), ("stuck", {}))

    def runTest(self):
        if self.profile.repo != "z_ad5x":
            self.skipTest("Драйвер zmod_tenz используется на AD5X")
        m = self.macros()
        tree, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        self.assertTrue(m.config.has_section("zmod_tenz"))
        host = m.host
        host.objects["pause_resume"] = SimpleNamespace()
        clock = PrinterClock()
        clock.bind(host.reactor)
        weights, start, attempts = {
            "first": ([20.], 150., 1),
            "retry": ([150., -150., 20.], 150., 3),
            "zero": ([0.], 0., 1),
            "stuck": ([150.] * 10, 150., 10),
        }[self.scenario]
        model = TenzModel(m, tree, directory, self.new, clock, weights)
        model.feed_weight(start)
        before = clock.now
        if self.scenario == "stuck":
            reason = "Cell Tare: Error. Weight: 150.0->150.0 https://wiki.zmod.link/FAQ/"
            with self.expect_command_error(host.command_error, reason):
                host.execute("LOAD_CELL_TARE")
            self.assertEqual(clock.now - before, 5.)
        else:
            host.execute("LOAD_CELL_TARE")
            self.assertIn("LOAD_CELL_TARE", host.chained)
            self.assertAlmostEqual(clock.now - before, .5 * (attempts - 1))
        self.assertEqual(model.commands, ["H1"] * attempts)
        self.assertEqual(model.sensor.get_status(clock.now)["temperature"], weights[-1])
        self.assertFalse(model.driver.sensor_thread.is_alive())

        # Команды контроля регистрирует и исполняет сам драйвер.
        host.execute("ZCONTROL_Z Z=15\nZCONTROL_PAUSE\nZCONTROL_ON")
        self.assertEqual((model.driver.z, model.driver.zcommand, model.driver.zcontrol), (15, 1, 1))
        host.execute("ZCONTROL_OFF\nZCONTROL_AUTO")
        self.assertEqual((model.driver.zcommand, model.driver.zcontrol), (2, 0))
