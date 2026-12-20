"""Камера, обслуживание и сетевые команды: проверка G-code без запуска shell."""
from types import SimpleNamespace
from unittest.mock import Mock

from harness import MatrixCase


class ServiceTest(MatrixCase):
    def runTest(self):
        m = self.macros()
        client = m.printer["gcode_macro _CLIENT_VARIABLE"]
        width, height = (640, 480) if client["ad5m"] else (1280, 720)
        commands = m.render("CAMERA_ON")
        self.assertIn(f'RUN_SHELL_COMMAND CMD=zcamera PARAMS="on {width} {height} 20 {client["video"]} 0 auto MJPEG RESTART"', commands)
        self.assertIn('RUN_SHELL_COMMAND CMD=cat PARAMS="/opt/config/mod_data/log/cam/cam.log"', commands)
        self.assertIn('RUN_SHELL_COMMAND CMD=zcamera PARAMS="on 800 600 15 /dev/video1 1 auto MJPEG RESTART"',
                      m.render("CAMERA_ON", WIDTH=800, HEIGHT=600, FPS=15,
                               VIDEO="/dev/video1", FS=1))
        self.assertIn('RUN_SHELL_COMMAND CMD=zcamera PARAMS="off"', m.render("CAMERA_OFF"))
        self.assertEqual(m.render("CAMERA_RESTART"),
                         ['RUN_SHELL_COMMAND CMD="s99camera" PARAMS="restart"'])
        for macro, command in (
                ("MEM", "zmem"), ("DATE_GET", "date"), ("SCREEN", "screen"),
                ("ZFLASH", "zflash"), ("RESTORE_TAR_CONFIG", "zrestore_tar_config"),
                ("RESET_PASSWD", "zreset_passwd"), ("_WIFI", "wifi")):
            self.assertEqual(m.render(macro), ["RUN_SHELL_COMMAND CMD=" + command])
        self.assertEqual(m.render("DATE_SET"),
                         ['RUN_SHELL_COMMAND CMD=zremote PARAMS="/bin/date 2024.01.01-00:00:00"'])
        self.assertEqual(m.render("DATE_SET", DT="2026.12.15-12:00:00"),
                         ['RUN_SHELL_COMMAND CMD=zremote PARAMS="/bin/date 2026.12.15-12:00:00"'])
        zone = m.render("SET_TIMEZONE")
        prefix = "/usr/share" if client["ad5m"] else "/usr/data/.mod/.zmod/usr/share"
        for region in ("Europe", "Asia"):
            self.assertIn(f'RUN_SHELL_COMMAND CMD=ls PARAMS="{prefix}/zoneinfo/{region}"', zone)
        self.assertEqual(zone[-1], "RUN_SHELL_COMMAND CMD=date")
        self.assertEqual(m.render("SET_TIMEZONE", ZONE="Asia/Yekaterinburg"),
                         ['RUN_SHELL_COMMAND CMD=ztimezone PARAMS="Asia/Yekaterinburg"',
                          "RUN_SHELL_COMMAND CMD=date"])
        for macro, mode in (("START_ZMOD", "up"), ("STOP_ZMOD", "stop")):
            self.assertEqual(m.render(macro),
                             [f'RUN_SHELL_COMMAND CMD=stop_zmod PARAMS="{mode} 1 1 1"'])
            self.assertEqual(m.render(macro, SCREEN=0, MOONRAKER=1, HTTP=0),
                             [f'RUN_SHELL_COMMAND CMD=stop_zmod PARAMS="{mode} 0 1 0"'])
        self.assertEqual(m.render("TEST_EMMC"),
                         ['RUN_SHELL_COMMAND CMD=zfs PARAMS="400 1 0 0"'])
        self.assertEqual(m.render("TEST_EMMC", SIZE=128, SYNC=0, FLASH=1, RANDOM=1),
                         ['RUN_SHELL_COMMAND CMD=zfs PARAMS="128 0 1 1"'])
        self.assertEqual(m.render("CLEAR_EMMC"),
                         ['RUN_SHELL_COMMAND CMD=clear_emmc PARAMS="1 0"'])
        self.assertEqual(m.render("CLEAR_EMMC", LOG=0, ANY=1),
                         ['RUN_SHELL_COMMAND CMD=clear_emmc PARAMS="0 1"'])
        self.assertEqual(m.render("ZSSH_ON"),
                         ['RUN_SHELL_COMMAND CMD=zssh PARAMS="START 127.0.0.1 22 user 8080 7125 \'NONE\' RESTART"'])
        self.assertEqual(m.render("ZSSH_ON", SSH_SERVER="example.invalid", SSH_PORT=2222,
                                  SSH_USER="test", VIDEO_PORT=18080, MOON_PORT=17125),
                         ['RUN_SHELL_COMMAND CMD=zssh PARAMS="START example.invalid 2222 test 18080 17125 \'NONE\' RESTART"'])
        self.assertEqual(m.render("ZSSH_OFF"),
                         ['RUN_SHELL_COMMAND CMD=zssh PARAMS="STOP 127.0.0.1 22 user 8080 7125 NONE RESTART"'])
        self.assertEqual(m.render("ZSSH_RESTART"),
                         ['RUN_SHELL_COMMAND CMD=zssh PARAMS="RESTART 127.0.0.1 22 user 8080 7125 NONE RESTART"',
                          "_CHECK_VERSION"])
        self.assertIn('RUN_SHELL_COMMAND CMD=zlink PARAMS="get"', m.render("ZLINK"))
        self.assertEqual(m.render("ZLINK", P="test", U="test", M=1, C=2),
                         ['RUN_SHELL_COMMAND CMD=zlink PARAMS="enable test test 1 2"'])
        self.assertIn('RUN_SHELL_COMMAND CMD=zlink PARAMS="disable"', m.render("ZLINK_OFF"))
        self.assertFalse(any(c.startswith("RUN_SHELL_COMMAND") for c in m.render("WEB")))
        self.assertEqual(m.render("WEB", MUTE=1)[-1], "RUN_SHELL_COMMAND CMD=zhttp")
        archive = m.render("TAR_CONFIG")
        self.assertLess(archive.index("RUN_SHELL_COMMAND CMD=screen"),
                        archive.index("RUN_SHELL_COMMAND CMD=tar_config"))

        # Сервисные макросы: проверяем команды и запреты, не запускаем shell.
        self.assertEqual(m.render("_RESET_Z_OFFSET"),
                         ["_T_RESET_Z_OFFSET" if client["c5pro"]
                          else "SET_GCODE_OFFSET FROM=guppy Z=0 MOVE=1"])
        for mode, speed, angle, chamber in (
                ("INTERNAL", 0, 105, (0.0, 0.0, 0.9, 0.3)),
                ("EXTERNAL", 1, 165, (0.5, 0.7, 0.0, 0.0))):
            commands = m.render("AIR_CIRCULATION_" + mode)
            if client["ad5m"]:
                self.assertEqual(commands, [
                    "SET_FAN_SPEED FAN=external_fan SPEED=1",
                    f"SET_FAN_SPEED FAN=internal_fan SPEED={speed}",
                    f"SET_SERVO SERVO=my_servo ANGLE={angle}"])
            elif client["c5pro"]:
                self.assertEqual(commands, [
                    f"SET_FAN_SPEED FAN={fan} SPEED={value}"
                    for fan, value in zip(("chamber_fan", "chamber_cool_fan",
                                           "chamber_heat_fan", "chamber_loop_fan"), chamber)])
            else:
                self.assertEqual(commands, [])
        self.assertEqual(m.render("_GLOBAL_SAVE", PARAM="test_flag", REBOOT=1),
                         ["SAVE_VARIABLE VARIABLE=test_flag VALUE=1", "REBOOT",
                          "RESPOND TYPE=command MSG=action:prompt_end"])
        self.assertEqual(m.render("_GLOBAL_SAVE"),
                         ["RESPOND TYPE=command MSG=action:prompt_end"])
        commands = m.render("SET_FILAMENT_SENSOR", SENSOR="test_sensor", ENABLE=0)
        self.assertTrue(commands[0].startswith("_SET_FILAMENT_SENSOR "))
        self.assertIn("SENSOR=test_sensor", commands[0])
        self.assertIn("ENABLE=0", commands[0])
        self.assertEqual(commands[1:], [] if client["c5pro"] and self.screen
                         else ["SAVE_VARIABLE VARIABLE=test_sensor VALUE=0"])
        commands = m.render("_GUPPY_MACRO")
        if client["ad5x"] or client["c5pro"]:
            self.assertEqual(commands, ["COLOR"])
        else:
            self.assertEqual(commands[0], "PLAY_MIDI")
            self.assertIn('RESPOND TYPE=command MSG="action:prompt_show"', commands)
        self.assertEqual(m.render("_SPAGHETTI_RESTART"), ["SPAGHETTI DO=RESTART"])
        self.assertEqual(m.render("SPAGHETTI"), ['RESPOND MSG="SPAGHETTI DO=START|STOP|RESTART|RELOAD|IGNORE"'])
        for state in ("standby", "paused", "printing"):
            m.printer["print_stats"]["state"] = state
            for action in ("start", "stop", "restart", "reload", "ignore"):
                if action == "restart" and state == "printing":
                    with self.expect_command_error(m.error, "Spaghetti restart is not allowed during printing", "SPAGHETTI"):
                        m.render("SPAGHETTI", DO=action)
                else:
                    for value in (action, action.upper()):
                        self.assertEqual(m.render("SPAGHETTI", DO=value),
                                         [f'RUN_SHELL_COMMAND CMD=chroot PARAMS="/usr/data/zmod/zmod/.shell/root/S99spaghetti {action}"'])
            with self.expect_command_error(m.error, "Unknown Spaghetti action", "SPAGHETTI"):
                m.render("SPAGHETTI", DO="invalid")
        m.printer["print_stats"]["state"] = "standby"

        # Публичные команды управления плагинами и глобальными параметрами.
        for macro, operation in (("ENABLE_PLUGIN", "Enable"),
                                 ("DISABLE_PLUGIN", "Disable")):
            self.assertEqual(m.render(macro),
                             [f'RUN_SHELL_COMMAND CMD=plugins PARAMS="recommend {operation}"'])
            self.assertEqual(m.render(macro, NAME="test_plugin"),
                             [f'RUN_SHELL_COMMAND CMD=plugins PARAMS="test_plugin {operation}"'])
        for macro in ("ENABLE_EXTRA_PLUGINS", "DISABLE_EXTRA_PLUGINS"):
            self.assertEqual(m.render(macro), ["PLUGINS"])
        self.assertEqual(m.render("GLOBAL"), ["_GLOBAL"])
        # Старый Klipper AD5M не поддерживает выбор плоскости для Spiral Z-Hop.
        if m.config.has_section("gcode_macro _G17"):
            for macro in ("G17", "G18", "G19"):
                self.assertEqual(m.render(macro), ["_G17"])
            commands = m.render("_G17")
            self.assertEqual(len(commands), 2)
            self.assertTrue(all(c.startswith('RESPOND PREFIX="info"') for c in commands))
            self.assertIn("Spiral/Auto Z-Hop", commands[0])
            self.assertIn("Normal or Sloped", commands[1])

        # Moonraker — внешняя граница, проверяем точный RPC и аргументы.
        remote = Mock()
        m.host.objects["webhooks"] = SimpleNamespace(call_remote_method=remote)
        self.assertEqual(m.render("SET_ACTIVE_SPOOL", ID=42), [])
        remote.assert_called_once_with("spoolman_set_active_spool", spool_id=42)
        remote.reset_mock()
        self.assertEqual(m.render("CLEAR_ACTIVE_SPOOL"), [])
        remote.assert_called_once_with("spoolman_set_active_spool", spool_id=None)
        remote.reset_mock()
        self.assertEqual(m.render("SET_ACTIVE_SPOOL"), [])
        remote.assert_not_called()

        # Пустые совместимые команды не должны запускать движение или shell.
        for macro in ("TIMELAPSE_TAKE_FRAME", "_CANCEL_PRINT"):
            self.assertEqual(m.render(macro), [])
        # Состояние экрана должно соответствовать выбранному режиму.
        self.assertEqual(m.printer["gcode_macro _SCREEN"]["screen"], self.screen)
        self.assertEqual(m.render("_SCREEN"), [])

        # Служебный макрос хранит прогресс уведомлений, сам ничего не отправляет.
        notify = m.printer["gcode_macro _NOTIFY_ON_PERCENT"]
        self.assertEqual(notify["notified_percent"], 0)
        self.assertEqual(notify["last_percent"], 0)
        m.host.set_variable("_NOTIFY_ON_PERCENT", "notified_percent", 40)
        m.host.set_variable("_NOTIFY_ON_PERCENT", "last_percent", 42)
        self.assertEqual(m.render("_NOTIFY_ON_PERCENT"), [])
        notify = m.printer["gcode_macro _NOTIFY_ON_PERCENT"]
        self.assertEqual(notify["notified_percent"], 40)
        self.assertEqual(notify["last_percent"], 42)

        # Перезагрузка диалога сохраняет номер страницы; сброс возвращает мастера настройки.
        self.assertEqual(m.render("_GLOBAL_RELOAD"), ["_GLOBAL N=1"])
        self.assertEqual(m.render("_GLOBAL_RELOAD", N=3), ["_GLOBAL N=3"])
        commands = m.render("_RESET_ZMOD")
        self.assertEqual(commands[0], 'RESPOND TYPE=command MSG="action:prompt_end"')
        self.assertIn("SAVE_VARIABLE VARIABLE=print_leveling VALUE=0", commands[1:-7])
        self.assertEqual("SAVE_VARIABLE VARIABLE=load_zoffset VALUE=1" in commands[1:-7],
                         not bool(client["c5pro"]))
        self.assertEqual("SAVE_VARIABLE VARIABLE=klipper_c5 VALUE=1" in commands[1:-7],
                         bool(client["c5pro"]))
        self.assertTrue(all(c.startswith("SAVE_VARIABLE VARIABLE=") for c in commands[1:-1]))
        self.assertEqual(commands[-7:], [
            "SAVE_VARIABLE VARIABLE=skip_lang VALUE=0",
            "SAVE_VARIABLE VARIABLE=skip_global VALUE=0",
            "SAVE_VARIABLE VARIABLE=skip_plugins VALUE=0",
            "SAVE_VARIABLE VARIABLE=skip_recommend VALUE=0",
            "SAVE_VARIABLE VARIABLE=skip_link VALUE=0",
            "SAVE_VARIABLE VARIABLE=skip_klipper VALUE=0",
            "REBOOT"])

        # Звуковые команды AD5M: частота и длительность в секундах.
        if m.config.has_section("gcode_macro M300"):
            self.assertEqual(m.render("M300"),
                             ['RUN_SHELL_COMMAND CMD=audio_freq PARAMS="freq -f 1000 -d 0.1"'])
            self.assertEqual(m.render("M300", S=440, P=250),
                             ['RUN_SHELL_COMMAND CMD=audio_freq PARAMS="freq -f 440 -d 0.25"'])
            self.assertEqual(m.render("M356"), [
                "M300 S1318 P50", "M300 S1244 P50", "M300 S1318 P50",
                "M300 S1244 P50", "M300 S1318 P50", "M300 S987 P50",
                "M300 S1174 P50", "M300 S1046 P50", "M300 S880 P100"])

        # Служебный вызов клиентских переменных не меняет состояние печати.
        self.assertEqual(m.render("_CLIENT_VARIABLE"), ["M105"])
        self.assertEqual(sum(bool(client[k]) for k in ("ad5m", "ad5x", "c5pro")), 1)
        self.assertLess(client["min_x"], client["max_x"])
        self.assertLess(client["min_y"], client["max_y"])
        self.assertTrue(client["min_x"] <= client["custom_park_x"] <= client["max_x"])

        # Менеджер плагинов получает модель и имя выбранного плагина.
        for macro, action, params, suffix in (
                ("PLUGINS", "menu", {}, ""),
                ("_PLUGIN_TOGGLE", "toggle", {"NAME": "test_plugin"}, " test_plugin"),
                ("_PLUGIN_UPD", "updates", {"NAME": "test_plugin"}, " test_plugin"),
                ("_PLUGINS_APPLY", "apply", {}, "")):
            self.assertEqual(m.render(macro, **params), [
                f'RUN_SHELL_COMMAND CMD=chroot PARAMS="python3 /usr/data/zmod/zmod/.shell/plugman/plugman.py {action} {client["model"]}{suffix}"'])

        # Расширение eMMC: только отдельные этапы, вне печати и паузы.
        if m.config.has_section("gcode_macro EXPAND_EMMC"):
            p = m.printer
            p["print_stats"]["state"] = "standby"
            p["pause_resume"]["is_paused"] = False
            p.setdefault("idle_timeout", {})["state"] = "Idle"
            p["configfile"]["settings"].setdefault("zmod", {})["language"] = self.lang
            for params, suffix in (({}, ""), ({"EXPAND_GPT": 1}, ' PARAMS="--expand-gpt"'),
                                   ({"EXPAND_EXT4": 1}, ' PARAMS="--expand-ext4"')):
                self.assertEqual(m.render("EXPAND_EMMC", **params),
                                 ["RUN_SHELL_COMMAND CMD=expand_emmc" + suffix])
            ru = self.lang == "ru"
            reason = ("Выполняйте этапы отдельно: EXPAND_EMMC, EXPAND_EMMC EXPAND_GPT=1, EXPAND_EMMC EXPAND_EXT4=1"
                      if ru else "Run stages separately: EXPAND_EMMC, EXPAND_EMMC EXPAND_GPT=1, EXPAND_EMMC EXPAND_EXT4=1")
            for params in ({"CONFIRM": 1}, {"EXPAND_GPT": 2}, {"EXPAND_EXT4": -1},
                           {"EXPAND_GPT": 1, "EXPAND_EXT4": 1}):
                with self.expect_command_error(m.error, reason, "EXPAND_EMMC"):
                    m.render("EXPAND_EMMC", **params)
            reason = ("Расширение eMMC запрещено во время печати и паузы" if ru
                      else "eMMC expansion is blocked during printing and pause")
            for state, paused, idle in (("printing", False, "Idle"), ("paused", False, "Idle"),
                                        ("standby", True, "Idle"), ("standby", False, "Printing")):
                p["print_stats"]["state"] = state
                p["pause_resume"]["is_paused"] = paused
                p["idle_timeout"]["state"] = idle
                for params in ({}, {"EXPAND_GPT": 1}, {"EXPAND_EXT4": 1}):
                    with self.expect_command_error(m.error, reason, "EXPAND_EMMC"):
                        m.render("EXPAND_EMMC", **params)
