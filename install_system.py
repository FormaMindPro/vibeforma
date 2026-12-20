"""Installer system: legacy migration, uninstall entry, shortcuts."""
import contextlib
import ctypes
import json
import os
import shutil
import subprocess
import sys

from install_core import (
    LEGACY_DIR_NAME,
    LEGACY_LINKS_PS,
    LNKS,
    SHORTCUTS_PS,
    UNINSTALL_KEY,
    UNINSTALL_VALUE_NAME,
    app_version,
    ps_escape,
    run_logged,
    write_ps1,
)


def legacy_dir():
    base = os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))
    return os.path.join(base, LEGACY_DIR_NAME)


def legacy_detected(path=None):
    """The old WhisperDictation folder with a config or models worth moving."""
    path = str(path or legacy_dir())
    if not os.path.isdir(path):
        return None
    if os.path.isfile(os.path.join(path, "config.json")):
        return path
    if os.path.isdir(os.path.join(path, "models")):
        return path
    return None


def migrate_legacy(target, legacy, log, model=None):
    """Copy the old config, hotwords and models into the new install."""
    moved = {"config": False, "models": 0, "hotwords": False}
    old_config = {}
    try:
        with open(os.path.join(legacy, "config.json"), encoding="utf-8") as f:
            old_config = json.load(f)
    except (OSError, ValueError):
        old_config = {}
    new_path = os.path.join(target, "config.json")
    if old_config and not os.path.exists(new_path):
        if model:
            old_config["model"] = model
            with open(new_path, "w", encoding="utf-8") as f:
                json.dump(old_config, f, ensure_ascii=False, indent=2)
        else:
            shutil.copy2(os.path.join(legacy, "config.json"), new_path)
        moved["config"] = True
    elif old_config and os.path.exists(new_path):
        # keep the new file, but do not lose the user's terms
        with contextlib.suppress(OSError, ValueError):
            with open(new_path, encoding="utf-8") as f:
                new_config = json.load(f)
            old_words = str(old_config.get("hotwords") or "").strip()
            if old_words and not str(new_config.get("hotwords") or "").strip():
                new_config["hotwords"] = old_words
                with open(new_path, "w", encoding="utf-8") as f:
                    json.dump(new_config, f, ensure_ascii=False, indent=2)
                moved["hotwords"] = True
    old_models = os.path.join(legacy, "models")
    if os.path.isdir(old_models):
        dest_root = os.path.join(target, "models")
        os.makedirs(dest_root, exist_ok=True)
        for name in sorted(os.listdir(old_models)):
            source = os.path.join(old_models, name)
            destination = os.path.join(dest_root, name)
            if not os.path.isdir(source) or os.path.exists(destination):
                continue
            try:
                shutil.copytree(source, destination)
                moved["models"] += 1
            except OSError as error:
                log.write(f"   [X] model {name} was not copied: {error}")
    if moved["config"]:
        log.write("   config.json moved from the old folder")
    if moved["hotwords"]:
        log.write("   hotwords merged into the existing config.json")
    if moved["models"]:
        log.write(f"   {moved['models']} model folder(s) copied from the old folder")
    log.write("   the old folder was copied, not deleted - remove it after a "
              "successful start")
    return moved


def remove_legacy_shortcuts(log, legacy=None):
    """Drop desktop/startup/start-menu shortcuts that point at the old folder."""
    legacy = legacy or legacy_dir()
    # the path is a literal in a double-quoted string; its wildcard
    # metacharacters are escaped in the script, where the pattern is built
    body = LEGACY_LINKS_PS.replace("__LEGACY__", ps_escape(legacy))
    path = write_ps1(body)
    try:
        result = run_logged(["powershell", "-NoProfile", "-ExecutionPolicy",
                             "Bypass", "-File", path], log)
    finally:
        os.remove(path)
    return "LEGACY_LINKS_REMOVED" in (result.stdout or "")


def uninstall_entry_values(target, version):
    """Per-user Add/Remove Programs values (no admin rights needed)."""
    script = os.path.join(target, "uninstall.cmd")
    return {
        "DisplayName": UNINSTALL_VALUE_NAME,
        "DisplayVersion": version,
        "Publisher": "FormaMindPro",
        "InstallLocation": target,
        "UninstallString": f'"{script}"',
        "QuietUninstallString": f'"{script}" --yes --keep-data',
        "NoModify": 1,
        "NoRepair": 1,
        "EstimatedSize": 1,
    }


def write_uninstall_entry(target, log, version=None, winreg_mod=None):
    """Register the product in Settings > Apps (current user)."""
    if winreg_mod is None:
        import winreg as winreg_mod
    values = uninstall_entry_values(target, version or app_version())
    try:
        key = winreg_mod.CreateKey(winreg_mod.HKEY_CURRENT_USER, UNINSTALL_KEY)
        try:
            for name, value in values.items():
                winreg_mod.SetValueEx(key, name, 0, winreg_mod.REG_SZ
                                      if isinstance(value, str)
                                      else winreg_mod.REG_DWORD, value)
        finally:
            winreg_mod.CloseKey(key)
    except OSError as error:
        log.write(f"   [X] the uninstall entry was not written: {error}")
        return False
    log.write("   Settings > Apps now lists VibeForma")
    return True


def remove_uninstall_entry(winreg_mod=None):
    if winreg_mod is None:
        import winreg as winreg_mod
    try:
        key = winreg_mod.OpenKey(winreg_mod.HKEY_CURRENT_USER, UNINSTALL_KEY, 0,
                                 winreg_mod.KEY_ALL_ACCESS)
    except OSError:
        return False
    winreg_mod.CloseKey(key)
    winreg_mod.DeleteKey(winreg_mod.HKEY_CURRENT_USER, UNINSTALL_KEY)
    return True


def merge_path_entries(current_path, target_dir):
    """Add ``target_dir`` to a semicolon-separated PATH string once.

    Deduplication is case-insensitive and ignores trailing path separators.
    Returns ``(new_path, changed)``.
    """
    cleaned = str(target_dir or "").strip().strip('"').rstrip("\\/")
    raw = str(current_path or "")
    if not cleaned:
        return raw, False
    # preserve drive roots such as "C:" as "C:\\"
    if len(cleaned) == 2 and cleaned[1] == ":":
        cleaned += "\\"
    needle = cleaned.rstrip("\\/").lower()
    entries = [part.strip() for part in raw.split(";") if part.strip()]
    for entry in entries:
        if entry.strip('"').rstrip("\\/").lower() == needle:
            return raw, False
    entries.append(cleaned)
    return ";".join(entries), True


def _broadcast_environment_change():
    """Notify Windows Explorer and shells that HKCU\\Environment changed."""
    if sys.platform != "win32":
        return
    with contextlib.suppress(Exception):
        hwnd_broadcast = 0xFFFF
        wm_settingchange = 0x001A
        smto_abortifhung = 0x0002
        result = ctypes.c_ulong()
        ctypes.windll.user32.SendMessageTimeoutW(
            hwnd_broadcast, wm_settingchange, 0, "Environment",
            smto_abortifhung, 5000, ctypes.byref(result))


def add_dir_to_user_path(target_dir, log=None, winreg_mod=None):
    """Append ``target_dir`` to HKCU\\Environment\\Path (idempotent, user-only).

    Never modifies HKLM system PATH. Returns True only when the registry
    value was actually updated; returns False on non-Windows, when already
    present, or on any registry error.
    """
    real_winreg = winreg_mod is None
    if real_winreg:
        if sys.platform != "win32":
            return False
        try:
            import winreg as winreg_mod
        except ImportError:
            return False
    cleaned = str(target_dir or "").strip()
    if not cleaned:
        return False
    try:
        access = winreg_mod.KEY_READ | winreg_mod.KEY_SET_VALUE
        key = winreg_mod.OpenKey(
            winreg_mod.HKEY_CURRENT_USER, "Environment", 0, access)
        try:
            try:
                current, reg_type = winreg_mod.QueryValueEx(key, "Path")
            except FileNotFoundError:
                current, reg_type = "", winreg_mod.REG_EXPAND_SZ
            if reg_type not in (winreg_mod.REG_SZ, winreg_mod.REG_EXPAND_SZ):
                reg_type = winreg_mod.REG_EXPAND_SZ
            merged, changed = merge_path_entries(current, cleaned)
            if not changed:
                if log is not None:
                    log.write(f"   PATH already contains {cleaned}")
                return False
            winreg_mod.SetValueEx(key, "Path", 0, reg_type, merged)
        finally:
            winreg_mod.CloseKey(key)
    except OSError as error:
        if log is not None:
            log.write(f"   [!] could not update user PATH: {error}")
        return False
    if real_winreg:
        _broadcast_environment_change()
    if log is not None:
        log.write(f"   added {cleaned} to user PATH")
    return True


def make_shortcuts(target, log):
    tdir = ps_escape(target.rstrip("\\") + "\\")
    body = SHORTCUTS_PS.replace("__TARGET__", tdir).replace("__LNK__", LNKS[0])
    path = write_ps1(body)
    try:
        run_logged(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", path], log)
    finally:
        os.remove(path)


def service_command(target):
    """The launch command: pythonw runs main.py, no .cmd association."""
    return [os.path.join(target, ".venv", "Scripts", "pythonw.exe"),
            os.path.join(target, "main.py")]


def run_service(target):
    subprocess.Popen(  # noqa: S603 - fixed paths, no user input
        service_command(target), cwd=target, close_fds=True)
