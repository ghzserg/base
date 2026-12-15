"""Камера, обслуживание и сетевые команды: проверка G-code без запуска shell."""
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
