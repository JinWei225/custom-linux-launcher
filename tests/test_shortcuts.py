import shlex

from launcher.config import AppSettings, Config, QuickLink, ShortcutsConfig, Snippet
from launcher.shortcuts import OWNED_PREFIX, _is_owned, _runs_launcher, desired_bindings, slug


def test_desired_bindings_cover_modes_apps_and_links():
    config = Config(
        shortcuts=ShortcutsConfig(
            launcher="<Control>space",
            files="<Super><Shift>f",
            clipboard="",
            clipboard_pause="",
            snippets="",
        ),
        apps={
            "code.desktop": AppSettings("code", "<Super><Shift>c"),
            "x.desktop": AppSettings("x"),
        },
        quicklinks=(
            QuickLink("Git Hub", "https://github.com", hotkey="<Super><Shift>g"),
            QuickLink("No Key", "https://a.b"),
        ),
        snippets=(Snippet("Sig", "Best", hotkey="<Super><Shift>1"), Snippet("None", "x")),
    )
    bindings = {b.key: b for b in desired_bindings(config, "/home/u/.local/bin/launcher")}
    assert bindings["launcher-main"].command == "/home/u/.local/bin/launcher"
    assert bindings["launcher-files"].command.endswith("--mode files")
    assert "launcher-clipboard" not in bindings  # unbound modes are not registered
    app = next(b for k, b in bindings.items() if k.startswith(OWNED_PREFIX + "app-"))
    assert shlex.split(app.command)[-2:] == ["--run", "app:code.desktop"]
    link = next(b for k, b in bindings.items() if k.startswith(OWNED_PREFIX + "link-"))
    assert shlex.split(link.command)[-1] == "quicklink:Git Hub"  # quoted: name has a space
    snippet = next(b for k, b in bindings.items() if k.startswith(OWNED_PREFIX + "snippet-"))
    assert shlex.split(snippet.command)[-1] == "snippet:Sig"
    assert bindings["launcher-notes"].command.endswith("--notes")  # on by default
    assert bindings["launcher-notes"].accel == "<Super><Shift>n"
    assert len(bindings) == 6


def test_slug_is_dconf_safe_and_distinct():
    assert slug("Git Hub!").startswith("git-hub-")
    assert slug("a b") != slug("a-b")
    assert all(c.isalnum() or c == "-" for c in slug("Ünïcode / weird:name"))


def test_owned_and_runs_launcher():
    base = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"
    assert _is_owned(base + "launcher-files/") and not _is_owned(base + "custom0/")
    assert _runs_launcher("/home/u/.local/bin/launcher --mode files", "/other/launcher")
    assert _runs_launcher("launcher", "/x/launcher")
    assert not _runs_launcher("ulauncher-toggle", "/x/launcher")
    assert not _runs_launcher("unbalanced 'quote", "/x/launcher")


# --- ShortcutWatcher -------------------------------------------------------------------
# Run in a child process with GSettings' in-memory backend, so the real desktop's
# shortcuts are never read or written.

_WATCHER_SCRIPT = r"""
import time
from gi.repository import Gio, GLib
from launcher import shortcuts
from launcher.config import Config, ShortcutsConfig

def wait(cond, timeout=3.0):
    end = time.monotonic() + timeout
    ctx = GLib.MainContext.default()
    while not cond() and time.monotonic() < end:
        ctx.iteration(False)
        time.sleep(0.005)
    return cond()

media = Gio.Settings.new(shortcuts.MEDIA_KEYS)
path = shortcuts.CUSTOM_BASE + "custom0/"
other = Gio.Settings.new_with_path(shortcuts.CUSTOM_SCHEMA, path)
other.set_string("name", "Vicinae")
other.set_string("command", "vicinae toggle")
other.set_string("binding", "<Control>space")
media.set_strv("custom-keybindings", [path])

config = Config(shortcuts=ShortcutsConfig(
    launcher="<Control>space", files="", clipboard="", clipboard_pause="", snippets=""))
LAUNCHER = "/x/bin/launcher"
problems = shortcuts.sync(config, LAUNCHER)
assert any("Vicinae" in p for p in problems), problems

fired = []
def resync():
    fired.append(shortcuts.sync(config, LAUNCHER))
watcher = shortcuts.ShortcutWatcher(resync, delay_ms=20)

# 1. The clashing custom shortcut is moved to another key in GNOME Settings.
other.set_string("binding", "<Alt>space")
assert wait(lambda: fired), "no callback after a custom shortcut was rebound"
assert fired[-1] == [], fired
main = shortcuts.CUSTOM_BASE + "launcher-main/"
assert main in media.get_strv("custom-keybindings")
assert Gio.Settings.new_with_path(shortcuts.CUSTOM_SCHEMA, main).get_string("binding") \
    == "<Control>space"
# Our own writes cause at most one more sync, which changes nothing: no loop.
assert wait(lambda: False, 0.3) is False and len(fired) <= 3, fired

# 2. A custom shortcut added later is watched too: taking the key back is a clash again.
new = shortcuts.CUSTOM_BASE + "custom1/"
media.set_strv("custom-keybindings", [*media.get_strv("custom-keybindings"), new])
wait(lambda: False, 0.2)  # let the list change settle
fired.clear()
added = Gio.Settings.new_with_path(shortcuts.CUSTOM_SCHEMA, new)
added.set_string("name", "Other")
added.set_string("binding", "<Control>space")
assert wait(lambda: fired), "a newly added custom shortcut is not watched"
assert any("'Other'" in p for p in fired[-1]), fired

# 3. After stop(), nothing fires.
watcher.stop()
fired.clear()
other.set_string("binding", "<Alt>x")
assert not wait(lambda: fired, 0.2), fired
print("OK")
"""


def _gnome_schemas_present() -> bool:
    from gi.repository import Gio

    source = Gio.SettingsSchemaSource.get_default()
    return (
        source is not None
        and source.lookup("org.gnome.settings-daemon.plugins.media-keys", True) is not None
    )


def test_watcher_resyncs_when_gnome_shortcuts_change(tmp_path):
    import os
    import subprocess
    import sys

    import pytest

    if not _gnome_schemas_present():
        pytest.skip("GNOME settings schemas not installed")
    env = {**os.environ, "GSETTINGS_BACKEND": "memory", "HOME": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-c", _WATCHER_SCRIPT], env=env, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0 and "OK" in result.stdout, result.stdout + result.stderr
