"""Ссылки, include, миграция и переключение режимов."""
import re
import tempfile
from pathlib import Path

from harness import ConfigTree, MatrixCase


class ConfigTest(MatrixCase):
    def check_links(self, tree):
        family = {"z_ff5m": "ff5m", "z_ad5x": "ad5x",
                  "z_c5pro": "c5pro"}[tree.profile.repo]
        expected = {"base.cfg": "base.cfg", "base_mod.cfg": "base_mod.cfg",
                    "base_display_off.cfg": "base_display_off.cfg",
                    "base_klippernew.cfg": "base_klippernew.cfg",
                    "client.cfg": "base_client.cfg",
                    "mod.cfg": family + "_mod.cfg",
                    "display_off.cfg": family + "_display_off.cfg",
                    "generic.cfg": family + "_generic.cfg",
                    "klippernew.cfg": family + "_klippernew.cfg",
                    family + "_config_native.cfg": family + "_config_native.cfg",
                    family + "_config_off.cfg": family + "_config_off.cfg"}
        if family == "ff5m":
            expected.update({
                "klipper11.cfg": ("ff5m_klipper11_pro.cfg"
                                  if tree.profile.machine == "Adventurer5MPro"
                                  else "ff5m_klipper11.cfg"),
                "ff5m_klipper11.cfg": "ff5m_klipper11.cfg",
                "switch_sensor.cfg": "ff5m_switch_sensor.cfg",
                "motion_sensor.cfg": "ff5m_motion_sensor.cfg",
                "switch_sensor_display_off.cfg": "ff5m_switch_sensor_display_off.cfg",
            })
        for name, target in expected.items():
            path = tree.mod / name
            self.assertTrue(path.is_symlink(), name)
            self.assertEqual(path.readlink(), tree.translated / target)
            self.assertTrue(path.is_file(), path)
        for name in ("shell.cfg", "moonraker.conf", "KAMP"):
            self.assertEqual((tree.mod / name).readlink(), tree.target / name)
            self.assertTrue((tree.mod / name).exists())
        for path in tree.mod.iterdir():
            self.assertTrue(path.is_symlink() and path.exists(), path)

    def check_mode(self, tree, screen, new, motion):
        includes = re.findall(r"^\[include (.*?)\]$", tree.printer.read_text(), re.M)
        self.assertEqual(includes.count("./mod/mod.cfg"), int(screen))
        self.assertEqual(includes.count("./mod/display_off.cfg"), int(not screen))
        self.assertEqual(includes.count("./mod/klippernew.cfg"), int(new))
        ad5m = tree.profile.repo == "z_ff5m"
        self.assertEqual(includes.count("./mod/klipper11.cfg"), int(ad5m and not new))
        for name, selected in {
            "motion_sensor.cfg": ad5m and motion,
            "switch_sensor.cfg": ad5m and not motion and screen,
            "switch_sensor_display_off.cfg": ad5m and not motion and not screen,
        }.items():
            self.assertEqual(includes.count("./mod/" + name), int(bool(selected)), name)
        for path in ("./mod_data/user.cfg", "./mod_data/plugins.cfg"):
            self.assertEqual(includes.count(path), 1)
        mode = "./mod/mod.cfg" if screen else "./mod/display_off.cfg"
        hardware = "printer.motor.cfg" if tree.profile.repo == "z_c5pro" else "printer.base.cfg"
        self.assertLess(includes.index(hardware), includes.index(mode))
        self.assertLess(includes.index(mode), includes.index("./mod_data/plugins.cfg"))
        self.assertLess(includes.index("./mod_data/plugins.cfg"),
                        includes.index("./mod_data/user.cfg"))
        if new or ad5m:
            klipper = "./mod/klippernew.cfg" if new else "./mod/klipper11.cfg"
            self.assertLess(includes.index(hardware), includes.index(klipper))
            self.assertLess(includes.index(klipper), includes.index(mode))
        self.assertNotIn("./mod/klipper13.cfg", includes)
        if new or not ad5m:
            self.assertIn("minimum_cruise_ratio:", tree.hardware.read_text())
            self.assertNotIn("max_accel_to_decel:", tree.hardware.read_text())
        else:
            self.assertIn("max_accel_to_decel:", tree.hardware.read_text())
            self.assertNotIn("minimum_cruise_ratio:", tree.hardware.read_text())

    def runTest(self):
        profile, lang, screen, new = self.profile, self.lang, self.screen, self.new
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            tree = ConfigTree(Path(path), profile, lang, self.context.generated)
            self.check_links(tree)
            tree.set_mode(screen, new, profile.motion)
            self.check_mode(tree, screen, new, profile.motion)
            # Меняем каждый параметр отдельно, затем все вместе и обратно.
            other_motion = 1 - profile.motion if profile.repo == "z_ff5m" else 0
            modes = [(not screen, new, profile.motion),
                     (screen, not new, profile.motion)]
            if profile.repo == "z_ff5m":
                modes.append((screen, new, other_motion))
            modes.append((not screen, not new, other_motion))
            for mode in modes:
                tree.set_mode(*mode)
                self.check_mode(tree, *mode)
                self.check_links(tree)
                tree.set_mode(screen, new, profile.motion)
                self.check_mode(tree, screen, new, profile.motion)
            # Восстановление после обновления со старыми include и дублями.
            contents = tree.printer.read_text()
            if new:
                contents = contents.replace("./mod/klippernew.cfg",
                                            "./mod/klipper13.cfg")
            contents += ("[include ./mod_data/user.cfg]\n"
                         "[include ./mod_data/plugins.cfg]\n")
            tree.printer.write_text(contents)
            tree.set_mode(screen, new, profile.motion)
            self.check_mode(tree, screen, new, profile.motion)
            # Повторный выбор ссылок должен исправлять устаревшую цель.
            link = tree.mod / "base.cfg"
            link.unlink()
            link.symlink_to(tree.translated / "base_mod.cfg")
            tree.create_links()
            self.check_links(tree)
            before = tree.printer.read_bytes(), tree.hardware.read_bytes()
            tree.set_mode(screen, new, profile.motion)
            self.assertEqual(before, (tree.printer.read_bytes(),
                                      tree.hardware.read_bytes()))
            tree.load(new)
