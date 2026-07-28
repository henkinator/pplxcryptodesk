"""External kill switch — read-only from the application's perspective.

The application NEVER creates or deletes ``control/KILL_SWITCH``. It is an
operator-managed file: ``touch control/KILL_SWITCH`` halts new entries,
``rm control/KILL_SWITCH`` resumes them. This module only ever reads.
"""

from __future__ import annotations

from pathlib import Path

DEFAULT_CONTROL_DIR = "control"
KILL_SWITCH_FILENAME = "KILL_SWITCH"


def kill_switch_path(control_dir: str | Path = DEFAULT_CONTROL_DIR) -> Path:
    """Return the path the kill switch file would live at.

    Does not check for existence and does not create any directories.
    """
    return Path(control_dir) / KILL_SWITCH_FILENAME


def is_active(control_dir: str | Path = DEFAULT_CONTROL_DIR) -> bool:
    """Return True if the kill switch file currently exists.

    This function performs a read-only filesystem check. It must never
    create, touch, or delete the file.
    """
    return kill_switch_path(control_dir).exists()
