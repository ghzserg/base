"""Выбор установленной Z-Mod VirtualSD для тестов чтения G-code."""
from harness import DEPS


def virtual_sd_source(tree, directory, new):
    # Stock: проверяем фактический результат fix_config.sh, а не FF checkout.
    # Klipper 14 AD5X получает другой файл из модификации.
    shell = DEPS / tree.profile.repo / ".shell"
    if tree.profile.repo == "z_ad5x":
        expected = shell / ("virtual_sdcard_new.py" if new else "virtual_sdcard.py")
    elif tree.profile.repo == "z_ff5m":
        expected = shell / "virtual_sdcard.py"
    else:
        raise AssertionError("Для C5 требуется выбор версии прошивки из установщика")
    if new:
        return expected
    installed = directory / "extras/virtual_sdcard.py"
    if installed.read_bytes() != expected.read_bytes():
        raise AssertionError(f"VirtualSD после установки не соответствует {expected}")
    return installed
