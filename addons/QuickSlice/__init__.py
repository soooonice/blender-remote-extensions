# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from . import preview, ui

def register():
    try:
        ui.register_ui()
    except Exception:
        ui.unregister_ui()
        raise

def unregister():
    for callback in (preview.sync_settings_from_presets, preview._restyle_tick):
        if bpy.app.timers.is_registered(callback):
            bpy.app.timers.unregister(callback)
    try:
        preview.cleanup()
    finally:
        ui.unregister_ui()
