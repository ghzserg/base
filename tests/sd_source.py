"""Выбор установленной Z-Mod VirtualSD для тестов чтения G-code."""
from contextlib import nullcontext
from functools import lru_cache
import re
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from harness import DEPS, load_module


def virtual_sd_source(tree, directory, new):
    # На новом Klipper только AD5X подменяет VirtualSD ссылкой из мода.
    # .shell/root/start.sh выбирает реализацию по наличию aio_executor.py.
    shell = DEPS / tree.profile.repo / ".shell"
    if new and tree.profile.repo != "z_ad5x":
        return directory / "extras/virtual_sdcard.py"
    if tree.profile.repo == "z_ad5x":
        aio = (directory / "extras/aio_executor.py").is_file()
        expected = shell / ("virtual_sdcard_new.py" if new and aio else "virtual_sdcard.py")
    elif tree.profile.repo == "z_ff5m":
        expected = shell / "virtual_sdcard.py"
    elif tree.profile.repo == "z_c5pro":
        # Та же версия снимка FF, которую использует fix_config.sh.
        version, = (tree.root / "usr/prog/PROGRAM/software").iterdir()
        expected = shell / "klipper" / f"{version.name}_virtual_sdcard.py"
    else:
        raise AssertionError(f"Неизвестный вариант VirtualSD: {tree.profile.repo}")
    if new:
        return expected
    installed = directory / "extras/virtual_sdcard.py"
    if installed.read_bytes() != expected.read_bytes():
        raise AssertionError(f"VirtualSD после установки не соответствует {expected}")
    return installed


@lru_cache(maxsize=None)
def c5_parser(work):
    # ARM/MIPS c_helper.so на x86 не запускается. Собираем только настоящий
    # парсер из форка C5, не эмулируем алгоритм разбора строки.
    # У stock снимка исходников этого парсера нет: ABI тот же, но
    # идентичность бинарника штатной прошивке здесь не проверяется.
    import cffi
    source = DEPS / "zmod_klipper_c5/klippy/chelper"
    library = work / "sd-gcode-parser.so"
    subprocess.run(["gcc", "-std=gnu11", "-O2", "-shared", "-fPIC",
                    str(source / "gcode_parser.c"), "-o", str(library)],
                   check=True, timeout=60)
    ffi = cffi.FFI()
    header = (source / "gcode_parser.h").read_text()
    ffi.cdef(re.sub(r"^\s*#.*$", "", header, flags=re.M))
    lib = ffi.dlopen(str(library))
    return SimpleNamespace(get_ffi=lambda: (ffi, lib))


def load_virtual_sd(source, tree, work):
    # Только C5 использует C-парсер при чтении файла.
    import sys
    context = (patch.dict(sys.modules, {"chelper": c5_parser(work)})
               if tree.profile.repo == "z_c5pro" else nullcontext())
    with context:
        return load_module(source.parent, source.name)
