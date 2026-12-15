"""Нагрев камеры C5 Pro."""
from harness import MatrixCase


class ChamberTest(MatrixCase):
    def runTest(self):
        if self.profile.machine != "Creator5Pro" or self.screen:
            self.skipTest("M191 проверяется на C5 Pro без родного экрана")
        m = self.macros()
        self.assertEqual(m.render("M191", S=50, R=40),
                         ["_T_HEATER TEMP=50.0 WAIT=1 MIN_TEMP=40.0"])
        self.assertIn('TEMPERATURE_WAIT SENSOR="heater_generic chamber_heater" MINIMUM=40.0',
                      m.render("_T_HEATER", TEMP=50, WAIT=1, MIN_TEMP=40))
        reason = ("Недопустимая температура камеры: 60.0" if self.lang == "ru"
                  else "Invalid chamber temperature: 60.0")
        with self.expect_command_error(m.error, reason, "_T_HEATER"):
            m.render("_T_HEATER", TEMP=50, WAIT=1, MIN_TEMP=60)
