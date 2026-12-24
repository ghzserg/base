"""Ссылки, include, миграция и переключение режимов."""
import re
import tempfile
from collections import Counter
from pathlib import Path

from harness import ConfigTree, FAMILIES, MatrixCase, klipper_dir


class ConfigTest(MatrixCase):
    def check_links(self, tree):
        family = FAMILIES[tree.profile.repo]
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
        self.assertEqual({path.name for path in tree.mod.iterdir()},
                         set(expected) | {"shell.cfg", "moonraker.conf", "KAMP"})

    def check_mode(self, tree, screen, new, motion):
        includes = re.findall(r"^\[include (.*?)\]$", tree.printer.read_text(), re.M)
        self.assertEqual(len(includes), len(set(includes)), includes)
        c5 = tree.profile.repo == "z_c5pro"
        if c5:
            backend = "usr/data/zmod/klipper" if new else "usr/prog/klipper"
            self.assertEqual(tree.c5_klipper_entrypoint(new),
                             Path(backend) / "klippy/klippy.py")
        anchor = "printer.motor.cfg" if c5 else "printer.base.cfg"
        screen_config = "./mod/mod.cfg" if screen else "./mod/display_off.cfg"
        if c5:
            for native in ("printer.override.cfg", "printer.base.cfg",
                           "printer.macro.cfg", "printer.motor.cfg"):
                if native in includes:
                    self.assertLess(includes.index(native), includes.index(screen_config))
        self.assertLess(includes.index(anchor), includes.index(screen_config))
        self.assertLess(includes.index(screen_config), includes.index("./mod_data/plugins.cfg"))
        if not c5 and (new or tree.profile.repo == "z_ff5m"):
            klipper = "./mod/klippernew.cfg" if new else "./mod/klipper11.cfg"
            self.assertEqual(includes.index(klipper), includes.index(anchor) + 1)
            self.assertLess(includes.index(klipper), includes.index(screen_config))
        self.assertNotIn("./mod/klipper13.cfg", includes)
        self.assertEqual(includes.count("./mod/mod.cfg"), int(screen))
        self.assertEqual(includes.count("./mod/display_off.cfg"), int(not screen))
        self.assertEqual(includes.count("./mod/klippernew.cfg"), int(new and not c5))
        ad5m = tree.profile.repo == "z_ff5m"
        self.assertEqual(includes.count("./mod/klipper11.cfg"), int(ad5m and not new))
        for name, selected in {
            "motion_sensor.cfg": ad5m and motion,
            "switch_sensor.cfg": ad5m and not motion and screen,
            "switch_sensor_display_off.cfg": ad5m and not motion and not screen,
        }.items():
            self.assertEqual(includes.count("./mod/" + name), int(bool(selected)), name)
        for name in ("motion_sensor.cfg", "switch_sensor.cfg", "switch_sensor_display_off.cfg"):
            path = "./mod/" + name
            if path in includes:
                self.assertLess(includes.index(screen_config), includes.index(path))
                self.assertLess(includes.index(path), includes.index("./mod_data/plugins.cfg"))
        for path in ("./mod_data/user.cfg", "./mod_data/plugins.cfg"):
            self.assertEqual(includes.count(path), 1)
        self.assertEqual(includes[-2:], ["./mod_data/plugins.cfg", "./mod_data/user.cfg"])
        if new or not ad5m:
            self.assertRegex(tree.hardware.read_text(), r"(?m)^minimum_cruise_ratio:")
            self.assertNotRegex(tree.hardware.read_text(), r"(?m)^max_accel_to_decel:")
        else:
            self.assertRegex(tree.hardware.read_text(), r"(?m)^max_accel_to_decel:")
            self.assertNotRegex(tree.hardware.read_text(), r"(?m)^minimum_cruise_ratio:")

    def check_include_tree(self, tree, included, screen):
        files = Counter(included)
        duplicates = [path for path, count in files.items() if count > 1]
        self.assertEqual(duplicates, [])
        self.assertTrue(all(path.is_relative_to(tree.root) for path in included))
        selected = (tree.mod / ("mod.cfg" if screen else "display_off.cfg")).resolve()
        inactive = (tree.mod / ("display_off.cfg" if screen else "mod.cfg")).resolve()
        plugin, user = (tree.data / (name + ".cfg") for name in ("plugins", "user"))
        self.assertNotIn(inactive, files)
        self.assertLess(included.index(selected), included.index(plugin))
        self.assertLess(included.index(plugin), included.index(user))

    def check_stock_overlay(self, tree, directory):
        shell = tree.target / ".shell"
        extras = directory / "extras"
        family = FAMILIES[tree.profile.repo]
        modules = ["zmod.py", "ens160.py"]
        if family != "ff5m":
            modules += ["zmod_color.py", "zmod_afc.py"]
        if family == "ad5x":
            modules += ["zmod_tenz.py", "zmod_ifs.py",
                        "zmod_ifs_switch_sensor.py", "zmod_ifs_motion_sensor.py"]
        for name in modules:
            self.assertEqual((extras / name).readlink(), shell / name)
            self.assertTrue((extras / name).is_file(), name)
        self.assertIn("zmod 1.1", (directory / "webhooks.py").read_text())
        self.assertIn("zmod save_variables 2", (extras / "save_variables.py").read_text())
        self.assertIn("zmod_1.0", (extras / "gcode_shell_command.py").read_text())
        self.assertFalse((extras / "load_cell_tare.py").is_symlink())
        self.assertFalse((extras / "load_cell_tare.py").exists())
        if family == "ff5m":
            self.assertIn("Zcontrol 1.25", (extras / "spi_temperature.py").read_text())
            self.assertIn("receive_time", (extras / "buttons.py").read_text())
            self.assertIn("zmod 1.3", (directory.parent / "start.sh").read_text())
            self.assertEqual((extras / "virtual_sdcard.py").read_bytes(),
                             (shell / "virtual_sdcard.py").read_bytes())
        elif family == "ad5x":
            native = klipper_dir(tree.profile, False) / "extras/virtual_sdcard.py"
            expected = native if "zmod 1.16" in native.read_text() else shell / "virtual_sdcard.py"
            self.assertEqual((extras / "virtual_sdcard.py").read_bytes(), expected.read_bytes())
        else:
            version, = (tree.root / "usr/prog/PROGRAM/software").iterdir()
            expected = shell / "klipper" / f"{version.name}_virtual_sdcard.py"
            self.assertEqual((extras / "virtual_sdcard.py").read_bytes(),
                             expected.read_bytes())
            self.assertNotIn("M400", (extras / "filament_switch_sensor.py").read_text())

    def runTest(self):
        profile, lang, screen, new = self.profile, self.lang, self.screen, self.new
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            tree = ConfigTree(Path(path), profile, lang, self.context.generated)
            tree.set_mode(screen, new, profile.motion)
            self.check_links(tree)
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
            # Восстановление порядка уже имеющихся include без дублей (#907).
            user = "[include ./mod_data/user.cfg]\n"
            plugins = "[include ./mod_data/plugins.cfg]\n"
            screen_include = ("[include ./mod/mod.cfg]\n" if screen
                              else "[include ./mod/display_off.cfg]\n")
            contents = tree.printer.read_text()
            for moved in (user, plugins):
                tree.printer.write_text(contents.replace(moved, "").replace(
                    screen_include, moved + screen_include))
                tree.set_mode(screen, new, profile.motion)
                self.check_mode(tree, screen, new, profile.motion)
                self.assertEqual(
                    contents.replace(user, "").replace(plugins, ""),
                    tree.printer.read_text().replace(user, "").replace(plugins, ""))
            # Переставляем существующие include Z-Mod, включая Klipper и датчик.
            contents = tree.printer.read_text()
            managed = re.findall(r"^\[include \./mod(?:_data)?/[^\]]+\]\n", contents, re.M)
            self.assertIn(screen_include, managed)
            reversed_includes = iter(reversed(managed))
            tree.printer.write_text(re.sub(
                r"^\[include \./mod(?:_data)?/[^\]]+\]\n",
                lambda _: next(reversed_includes), contents, flags=re.M))
            tree.set_mode(screen, new, profile.motion)
            self.check_mode(tree, screen, new, profile.motion)
            # Дополнительный include и комментарии не требуют исправления,
            # пока порядок известных конфигураций не нарушен.
            extra = "[include ./mod_data/extra.cfg]\n"
            (tree.data / "extra.cfg").write_text("# Дополнительная конфигурация\n")
            contents = "# Конфигурация принтера\n" + tree.printer.read_text().replace(
                screen_include, "# Конфигурация Z-Mod\n" + screen_include + extra)
            tree.printer.write_text(contents)
            tree.set_mode(screen, new, profile.motion)
            self.assertEqual(contents, tree.printer.read_text())
            # Дополнительный include после user.cfg также нарушает порядок.
            tree.printer.write_text(contents.replace(extra, "").replace(user, user + extra))
            tree.set_mode(screen, new, profile.motion)
            self.check_mode(tree, screen, new, profile.motion)
            self.assertEqual(tree.printer.read_text().count(extra), 1)
            (tree.data / "plugins.cfg").write_text("[bed_mesh]\nhorizontal_move_z: 2\n")
            with (tree.data / "user.cfg").open("a") as user_config:
                user_config.write("\n[bed_mesh]\nhorizontal_move_z: 5\n")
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
            clean_tree, _, directory = self.context.config(profile, lang, screen, new)
            if not new:
                self.check_stock_overlay(clean_tree, directory)
            cfg, included = tree.load(directory)
            self.check_include_tree(tree, included, screen)
            self.assertEqual(cfg.getfloat("bed_mesh", "horizontal_move_z"), 5.)
            if profile.repo == "z_ff5m":
                toggle = "filament_switch_sensor e0_sensor"
                motion = "filament_motion_sensor e0_sensor"
                self.assertEqual(cfg.has_section(toggle), not profile.motion)
                self.assertEqual(cfg.has_section(motion), bool(profile.motion))
                if not profile.motion and not screen:
                    self.assertEqual(cfg.get(toggle, "runout_gcode").strip(), "_RUNOUT_ACTION")
