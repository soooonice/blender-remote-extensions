# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from bpy.props import PointerProperty
from .common import INSTANCE_KEY, CLEANUP_KEY, LEGACY_CLEANUP_KEY, redraw_viewports
from .overlay import QuickFamilyOverlay
from .settings import QuickFamilyPreferences, QUICKFAMILY_PG_settings, VIEW3D_PT_quick_family

_overlay = None

@bpy.app.handlers.persistent
def depsgraph_callback(scene, depsgraph):
    if _overlay is None:
        return
    if not hasattr(scene, "quick_family"):
        return

    _overlay.depsgraph_update(
        scene,
        depsgraph
    )


@bpy.app.handlers.persistent
def undo_redo_callback(*args):
    if _overlay is not None:
        _overlay.invalidate_all()

    redraw_viewports()


@bpy.app.handlers.persistent
def load_pre_callback(*args):
    if _overlay is not None:
        _overlay.stop()


@bpy.app.handlers.persistent
def load_post_callback(*args):
    if _overlay is not None:
        _overlay.invalidate_all()
        _overlay.start()
        bpy.app.driver_namespace[
            INSTANCE_KEY
        ] = _overlay
        bpy.app.driver_namespace[
            CLEANUP_KEY
        ] = unregister

    redraw_viewports()


# ============================================================
# REGISTRATION
# ============================================================

CLASSES = (
    QuickFamilyPreferences,
    QUICKFAMILY_PG_settings,
    VIEW3D_PT_quick_family,
)


@bpy.app.handlers.persistent
def before_save_or_history(*args):
    if _overlay: _overlay.restore_names()


def handler_pairs():

    handlers = bpy.app.handlers
    return (
        (handlers.save_pre,before_save_or_history),
        (handlers.undo_pre,before_save_or_history),
        (handlers.redo_pre,before_save_or_history),
        (
            handlers.depsgraph_update_post,
            depsgraph_callback
        ),
        (
            handlers.undo_post,
            undo_redo_callback
        ),
        (
            handlers.redo_post,
            undo_redo_callback
        ),
        (
            handlers.load_pre,
            load_pre_callback
        ),
        (
            handlers.load_post,
            load_post_callback
        ),
    )


def register():

    global _overlay

    ns = bpy.app.driver_namespace

    # --------------------------------------------------------
    # Remove previous Quick Family version
    # --------------------------------------------------------

    cleanup = ns.get(CLEANUP_KEY)
    if callable(cleanup):
        cleanup()

    # --------------------------------------------------------
    # Remove previous Hierarchy Overlay test script
    # --------------------------------------------------------

    legacy_cleanup = ns.get(
        LEGACY_CLEANUP_KEY
    )
    if callable(legacy_cleanup):
        legacy_cleanup()

    registered_classes = []
    try:
        for cls in CLASSES:
            bpy.utils.register_class(cls)
            registered_classes.append(cls)
        bpy.types.Scene.quick_family = PointerProperty(
            type=QUICKFAMILY_PG_settings
        )
        _overlay = QuickFamilyOverlay()
        for handler_list, callback in handler_pairs():
            if callback not in handler_list:
                handler_list.append(callback)
        _overlay.start()
        ns[INSTANCE_KEY] = _overlay
        ns[CLEANUP_KEY] = unregister
    except Exception:
        if _overlay is not None:
            _overlay.stop()
            _overlay = None
        for handler_list, callback in handler_pairs():
            while callback in handler_list:
                handler_list.remove(callback)
        if hasattr(bpy.types.Scene, "quick_family"):
            del bpy.types.Scene.quick_family
        for cls in reversed(registered_classes):
            try:
                bpy.utils.unregister_class(cls)
            except RuntimeError:
                pass
        ns.pop(INSTANCE_KEY, None)
        ns.pop(CLEANUP_KEY, None)
        raise

    redraw_viewports()

    print("[Quick Family] Enabled")


def unregister():

    global _overlay
    if _overlay is not None:
        _overlay.stop()
        _overlay = None
    for handler_list, callback in handler_pairs():
        while callback in handler_list:
            handler_list.remove(callback)
    if hasattr(bpy.types.Scene, "quick_family"):
        del bpy.types.Scene.quick_family
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass

    ns = bpy.app.driver_namespace

    ns.pop(INSTANCE_KEY, None)
    ns.pop(CLEANUP_KEY, None)

    redraw_viewports()

    print("[Quick Family] Disabled")
