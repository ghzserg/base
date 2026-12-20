"""Мутационное тестирование: исходный код → дефект → исходный код."""
import argparse
import configparser
import io
import logging
import os
import sys
import tempfile
import traceback
import unittest
from dataclasses import replace
from pathlib import Path

from execution_test import ExecutionTest
from excluded_fans_test import ExcludedFansTest
from harness import MatrixContext, PROFILES
from historical_test import ContractViolation, HistoricalTest, MUTATIONS as MACRO_MUTATIONS, Mutation, mutate_config
from module_sensors_test import ModuleSensorsTest, PYTHON_MUTATIONS
from module_afc_test import ModuleAfcTest, AFC_MUTATIONS
from md5_file_test import Md5FileTest, MD5_FILE_MUTATIONS
from print_file_test import PrintFileTest, FILE_MUTATIONS
from motion_state_test import MOTION_MUTATIONS, MotionStateTest
from ifs_lifecycle_test import IFS_LIFECYCLE_MUTATIONS, IfsLifecycleTest
from c5_sd_lifecycle_test import C5_SD_MUTATIONS, C5SdLifecycleTest
from filament_menu_test import FILAMENT_MENU_MUTATIONS, FilamentMenuTest
from ad5x_homing_test import AD5X_HOMING_MUTATIONS, Ad5xHomingTest


SD_MUTATION = Mutation("sd_ifs_offset", "z_ad5x / cc041fd", "sd_ifs", "AD5X", False,
                       "virtual_sdcard.py",
                       "self.file_position = self.next_file_position\n                    continue",
                       "continue", "sd.ifs_offset")
SD_CONTROL_MUTATIONS = (
    Mutation("sd_control_character_offset", "искусственная / UTF-8",
             "sd_control", "AD5M-switch", False, "virtual_sdcard.py",
             "len(line.encode()) + 1", "len(line) + 1", "sd.control_offset"),
    Mutation("sd_control_cancel_offset", "искусственная / отмена SD",
             "sd_control", "AD5M-switch", False, "virtual_sdcard.py",
             "self.print_stats.note_cancel()\n        self.file_position = self.file_size = 0.",
             "self.print_stats.note_cancel()", "sd.cancel_offset"),
    Mutation("pause_no_sd_pause", "искусственная / PauseResume",
             "sd_control", "AD5M-switch", False, "pause_resume.py",
             "self.v_sd.do_pause()", "pass", "sd.pause"),
    Mutation("pause_no_sd_resume", "искусственная / PauseResume",
             "sd_control", "AD5M-switch", False, "pause_resume.py",
             "self.v_sd.do_resume()", "pass", "sd.resume"),
    Mutation("pause_no_restore", "искусственная / PAUSE_STATE",
             "sd_control", "AD5M-switch", False, "pause_resume.py",
             'self.gcode.run_script_from_command(\n            "RESTORE_GCODE_STATE NAME=PAUSE_STATE MOVE=1 MOVE_SPEED=%.4f"\n            % (velocity))',
             "pass", "pause.restore"),
    Mutation("pause_cancel_no_clear", "искусственная / флаги отмены",
             "sd_control", "AD5M-switch", False, "pause_resume.py",
             "self.cmd_CLEAR_PAUSE(gcmd)", "pass", "pause.clear"),
)
SD_FEATURE_MUTATIONS = (
    Mutation("sd_feature_ignore_label", "искусственная / VirtualSD",
             "sd_feature", "AD5M-switch", False, "virtual_sdcard.py",
             "self.feature = match.group(1).strip()", "pass", "sd.feature"),
    Mutation("sd_feature_bytes_constant", "искусственная / VirtualSD bytes",
             "sd_feature", "C5-Pro", False, "virtual_sdcard.py",
             "self.feature = match.group(1).decode(", "self.feature = b'FILL'.decode(", "sd.feature"),
    Mutation("sd_feature_seek_stale", "искусственная / позиция VirtualSD",
             "sd_feature", "AD5X", False, "virtual_sdcard.py",
             'if self.next_file_position != next_file_position:\n                self.feature = ""',
             'if self.next_file_position != next_file_position:\n                pass', "sd.feature"),
)
FAN_MUTATION = Mutation("fan_queue_no_coalesce", "Klipper 14 / GCodeRequestQueue",
                        "alternating", "AD5M-switch", False, "output_pin.py",
                        "while pos + 1 < len(rqueue) and rqueue[pos + 1][0] <= next_time:",
                        "while False:", "fans.queue")
C5_FAN_MUTATION = Mutation("c5_fan_queue_no_coalesce", "zmod_klipper_c5 / PWM",
                           "empty_alternating", "C5-Pro", False, "fan.py",
                           "while len(queue) > 1 and queue[1][0] <= next_time:",
                           "while False:", "fans.queue")
MUTATIONS = (MACRO_MUTATIONS + PYTHON_MUTATIONS + (SD_MUTATION, FAN_MUTATION, C5_FAN_MUTATION)
             + MOTION_MUTATIONS + IFS_LIFECYCLE_MUTATIONS + SD_CONTROL_MUTATIONS
             + SD_FEATURE_MUTATIONS + C5_SD_MUTATIONS + AFC_MUTATIONS + MD5_FILE_MUTATIONS + FILE_MUTATIONS
             + FILAMENT_MENU_MUTATIONS + AD5X_HOMING_MUTATIONS)


class MutationMechanismTest(unittest.TestCase):
    def test_exact_replacement(self):
        mutation = MUTATIONS[0]
        cfg = configparser.ConfigParser(interpolation=None)
        cfg[mutation.section] = {"gcode": mutation.fixed}
        mutate_config(cfg, mutation)
        self.assertEqual(cfg.get(mutation.section, "gcode"), mutation.faulty)
        with self.assertRaises(ValueError):
            mutate_config(cfg, mutation)

    def test_reject_ambiguous_replacement(self):
        mutation = MUTATIONS[0]
        cfg = configparser.ConfigParser(interpolation=None)
        cfg[mutation.section] = {"gcode": mutation.fixed + "\n" + mutation.fixed}
        with self.assertRaisesRegex(ValueError, "найдено 2"):
            mutate_config(cfg, mutation)
        self.assertEqual(cfg.get(mutation.section, "gcode"),
                         mutation.fixed + "\n" + mutation.fixed)

    def test_reject_noop(self):
        mutation = replace(MUTATIONS[0], faulty=MUTATIONS[0].fixed)
        cfg = configparser.ConfigParser(interpolation=None)
        cfg[mutation.section] = {"gcode": mutation.fixed}
        with self.assertRaisesRegex(ValueError, "код не изменён"):
            mutate_config(cfg, mutation)

    def test_replace_one_occurrence(self):
        mutation = replace(MUTATIONS[0], fixed="A\nB", faulty="C\nD",
                           occurrences=2, index=1)
        cfg = configparser.ConfigParser(interpolation=None)
        cfg[mutation.section] = {"gcode": "A\n B\nA\n B"}
        mutate_config(cfg, mutation)
        self.assertEqual(cfg.get(mutation.section, "gcode"), "A\n B\nC\nD")


def evaluate(context, spec, mutation=None):
    profile = next(p for p in PROFILES if p.name == spec.profile)
    # Минимальное воспроизведение исторической ошибки; обычный historical
    # дополнительно проверяет контракт во всех применимых режимах.
    if spec == SD_MUTATION or spec in SD_CONTROL_MUTATIONS or spec in SD_FEATURE_MUTATIONS:
        case = ExecutionTest(context, profile, "en", spec.screen, False, spec.check,
                             dict(ExecutionTest.SCENARIOS)[spec.check])
    elif spec in (FAN_MUTATION, C5_FAN_MUTATION):
        case = ExcludedFansTest(context, profile, "en", spec.screen, True, spec.check)
    elif spec in MOTION_MUTATIONS:
        case = MotionStateTest(context, profile, "en", spec.screen, False, spec.check)
    elif spec in IFS_LIFECYCLE_MUTATIONS:
        case = IfsLifecycleTest(context, profile, "en", spec.screen, False, spec.check,
                                dict(IfsLifecycleTest.SCENARIOS)[spec.check])
    elif spec in C5_SD_MUTATIONS:
        case = C5SdLifecycleTest(context, profile, "en", spec.screen, False, spec.check,
                                dict(C5SdLifecycleTest.SCENARIOS)[spec.check])
    elif spec in FILAMENT_MENU_MUTATIONS:
        case = FilamentMenuTest(context, profile, "en", spec.screen, False, spec.check)
    elif spec in AD5X_HOMING_MUTATIONS:
        case = Ad5xHomingTest(context, profile, "en", spec.screen, False, spec.check)
    elif spec in AFC_MUTATIONS:
        case = ModuleAfcTest(context, profile, "en", spec.screen, False)
    elif spec in FILE_MUTATIONS:
        case = PrintFileTest(context, profile, "en", spec.screen, False)
    elif spec in MD5_FILE_MUTATIONS:
        case = Md5FileTest(context, profile, "en", spec.screen, False)
    else:
        test = ModuleSensorsTest if spec in PYTHON_MUTATIONS else HistoricalTest
        case = test(context, profile, "en", spec.screen, False)
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setLevel(logging.WARNING)
    root = logging.getLogger()
    root.addHandler(handler)
    status, detail = "PASS", ""
    try:
        if (spec in (SD_MUTATION, FAN_MUTATION, C5_FAN_MUTATION)
                or spec in MOTION_MUTATIONS or spec in IFS_LIFECYCLE_MUTATIONS
                or spec in SD_CONTROL_MUTATIONS or spec in SD_FEATURE_MUTATIONS or spec in C5_SD_MUTATIONS
                or spec in FILAMENT_MENU_MUTATIONS or spec in AD5X_HOMING_MUTATIONS):
            case.runTest(mutation)
        else:
            case.run_contract(spec.check, mutation)
    except ContractViolation as error:
        status, detail = ("EXPECTED" if error.code == spec.expected else "OTHER_FAILURE"), str(error)
    except Exception:
        status, detail = "ERROR", traceback.format_exc()
    finally:
        root.removeHandler(handler)
        handler.close()
    if output.getvalue():
        return "ERROR", detail + "\nНеожиданный лог:\n" + output.getvalue()
    return status, detail


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mutations", nargs="*", help="Имена выбранных мутаций")
    args = parser.parse_args()
    selected = set(args.mutations)
    unknown = selected - {spec.name for spec in MUTATIONS}
    if unknown:
        parser.error("Неизвестные мутации: " + ", ".join(sorted(unknown)))
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(MutationMechanismTest)
    if not unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite).wasSuccessful():
        return 1
    rows = []
    with tempfile.TemporaryDirectory(prefix="zmod-mutation-") as work:
        context = MatrixContext(Path(work))
        for spec in MUTATIONS:
            if selected and spec.name not in selected:
                continue
            print(f"\n=== {spec.name} / {spec.source} / {spec.profile} ===", flush=True)
            baseline, detail = evaluate(context, spec)
            print(f"BASELINE: {baseline} {detail}", flush=True)
            if baseline != "PASS":
                rows.append((spec, "BASELINE_FAIL", detail))
                continue
            changed, detail = evaluate(context, spec, spec)
            print(f"MUTANT: {changed} {detail}", flush=True)
            recovery, recovery_detail = evaluate(context, spec)
            print(f"RECOVERY: {recovery} {recovery_detail}", flush=True)
            if recovery != "PASS":
                rows.append((spec, "RECOVERY_FAIL", recovery_detail))
            elif changed == "EXPECTED":
                rows.append((spec, "KILLED", detail))
            elif changed == "PASS":
                rows.append((spec, "SURVIVED", "Контракт не обнаружил изменение"))
            else:
                rows.append((spec, "INVALID", detail))
    counts = {status: sum(value == status for _, value, _ in rows)
              for status in ("KILLED", "SURVIVED", "INVALID", "BASELINE_FAIL", "RECOVERY_FAIL")}
    measured = counts["KILLED"] + counts["SURVIVED"]
    report = ["## Мутационные тесты Z-Mod", "",
              " | ".join(f"{key}: {value}" for key, value in counts.items()), "",
              f"Подтверждённое обнаружение: {counts['KILLED']}/{measured} применимых измерений."
              if measured else "Нет валидных измерений.", "",
              "| Мутация | Источник | Профиль | Результат | Контракт |",
              "|---|---|---|---|---|"]
    for spec, status, detail in rows:
        report.append(f"| {spec.name} | {spec.source} | {spec.profile} | {status} | {spec.expected} |")
    for spec, status, detail in rows:
        if status != "KILLED":
            report.extend(["", f"### {spec.name}: {status}", "", "~~~text", detail, "~~~"])
    text = "\n".join(report) + "\n"
    print(text, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as output:
            output.write(text)
    # SURVIVED требует усиления теста либо доказательства эквивалентности;
    # ошибки стенда и неудачный baseline не увеличивают показатель.
    return int(not rows or counts["KILLED"] != len(rows))


if __name__ == "__main__":
    sys.exit(main())
