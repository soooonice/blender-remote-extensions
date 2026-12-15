# SPDX-License-Identifier: GPL-3.0-or-later
"""In-memory expansion, selection and popup state for QuickCollection."""

from collections.abc import Iterable
from dataclasses import dataclass, field

from .collection_tree import (
    ancestor_paths,
    append_path,
    find_collection_paths,
    find_layer_paths,
    prune_expanded_paths,
    remap_branch_path,
    resolve_branch,
    resolve_branch_from_root,
)


@dataclass
class SelectionState:
    selected_paths: set[str] = field(default_factory=set)
    active_path: str = ""
    anchor_path: str = ""

    def select_single(self, path: str) -> None:
        self.selected_paths.clear()
        if path:
            self.selected_paths.add(path)
        self.active_path = self.anchor_path = path

    def toggle_select(self, path: str) -> None:
        if not path:
            return
        if path in self.selected_paths:
            self.selected_paths.remove(path)
            self._repair_focus()
        else:
            self.selected_paths.add(path)
            self.active_path = self.anchor_path = path

    def select_range(self, visible_paths: Iterable[str], target_path: str) -> None:
        """Replace the selection using visible row order, keeping the Shift anchor."""
        visible = list(visible_paths)
        if not target_path or target_path not in visible:
            return
        if self.anchor_path not in visible:
            self.select_single(target_path)
            return
        start, end = sorted((visible.index(self.anchor_path), visible.index(target_path)))
        self.selected_paths.clear()
        self.selected_paths.update(visible[start:end + 1])
        self.active_path = target_path

    def prune_selection(self, valid_paths: Iterable[str]) -> None:
        """Remove stale branches. Pass the full tree to preserve collapsed selections."""
        self.selected_paths.intersection_update(valid_paths)
        self._repair_focus()

    def remap_paths(self, old_path: str, new_path: str) -> None:
        """Keep selection and focus on a branch after reparenting."""
        remapped = {remap_branch_path(path, old_path, new_path) for path in self.selected_paths}
        self.selected_paths.clear()
        self.selected_paths.update(remapped)
        self.active_path = remap_branch_path(self.active_path, old_path, new_path)
        self.anchor_path = remap_branch_path(self.anchor_path, old_path, new_path)

    def clear_selection(self) -> None:
        self.select_single("")

    def _repair_focus(self) -> None:
        if self.active_path not in self.selected_paths:
            self.active_path = min(self.selected_paths, default="")
        if self.anchor_path not in self.selected_paths:
            self.anchor_path = self.active_path


ViewKey = tuple[int, str]


@dataclass(frozen=True)
class BrowserState:
    """Draw snapshot, keyed by window pointer in BROWSERS.

    Rows contain (path, depth) in visible display order. Width is in UI units.
    The name column fraction is the split used to draw each row.
    The popup region is valid only during this popup's lifetime.
    """

    region: object
    rows: tuple[tuple[str, int], ...]
    panel_width: float
    name_column_fraction: float
    view_key: ViewKey


@dataclass
class DragState:
    """Gesture state, keyed by window pointer in DRAGS.

    Pending coordinates are window pixels. Preview is a (target path, position)
    pair, using BEFORE, AFTER, or INSIDE.
    """

    source: str = ""
    sources: tuple[str, ...] = ()
    pending: tuple[str, int, int] | None = None
    click_modifiers: tuple[bool, bool] | None = None
    suppress_click: bool = False
    preview: tuple[str, str] | None = None
    workspace: object | None = None
    window: object | None = None

    def clear(self) -> None:
        if self.source:
            if self.workspace is not None:
                try:
                    self.workspace.status_text_set(None)
                except (ReferenceError, RuntimeError):
                    pass
            if self.window is not None:
                try:
                    self.window.cursor_modal_restore()
                except (ReferenceError, RuntimeError):
                    pass
        self.source = ""
        self.sources = ()
        self.pending = None
        self.preview = None


EXPANDED_BRANCHES: dict[ViewKey, set[str]] = {}
SELECTIONS: dict[ViewKey, SelectionState] = {}
BROWSERS: dict[int, BrowserState] = {}
DRAGS: dict[int, DragState] = {}


def branch_state_key(context) -> ViewKey | None:
    scene = context.scene
    view_layer = context.view_layer
    if scene is None or view_layer is None:
        return None
    return scene.session_uid, view_layer.name


def expanded_set(context, *, create: bool = False) -> set[str]:
    key = branch_state_key(context)
    if key is None:
        return set()
    if create:
        return EXPANDED_BRANCHES.setdefault(key, set())
    return EXPANDED_BRANCHES.get(key, set())


def selection_state(context) -> SelectionState:
    """Return the popup selection for this scene and view layer."""
    key = branch_state_key(context)
    if key is None:
        return SelectionState()
    if key not in SELECTIONS:
        SELECTIONS[key] = SelectionState()
    return SELECTIONS[key]


def _expand_ancestors(context, paths: Iterable[str]) -> None:
    # The root row is always expanded by tree_rows.
    ancestors = {parent for path in paths for parent in ancestor_paths(path)[1:]}
    if ancestors:
        expanded_set(context, create=True).update(ancestors)


def expand_to_targets(context) -> list[str]:
    """Reveal the active layer and all branches containing selected objects."""
    view_layer = context.view_layer
    if view_layer is None:
        return []
    root = view_layer.layer_collection
    active = find_layer_paths(root, view_layer.active_layer_collection)
    object_collections = {
        collection.session_uid
        for obj in (getattr(context, "selected_objects", None) or ())
        for collection in obj.users_collection
    }
    linked = find_collection_paths(root, object_collections)
    paths = list(dict.fromkeys(active + linked))
    _expand_ancestors(context, paths)
    return paths


def prune_session_branches(context, *, live_scene_uids: Iterable[int] | None = None) -> None:
    """Prune stale expansion paths and optionally discard state for deleted scenes."""
    if live_scene_uids is not None:
        live = set(live_scene_uids)
        for states in (EXPANDED_BRANCHES, SELECTIONS):
            for key in tuple(states):
                if key[0] not in live:
                    del states[key]
    key = branch_state_key(context)
    if key in EXPANDED_BRANCHES:
        expanded = EXPANDED_BRANCHES[key]
        prune_expanded_paths(context.view_layer.layer_collection, expanded)
        if not expanded:
            del EXPANDED_BRANCHES[key]


def focused_branch(context, *, visible_layers=None):
    """Return (layer, path) for the currently selected or active collection."""
    view_layer = context.view_layer
    if view_layer is None:
        return None, ""
    root = view_layer.layer_collection
    sel = selection_state(context)
    if sel.active_path:
        layer = (
            visible_layers.get(sel.active_path)
            if visible_layers is not None
            else None
        )
        if layer is None:
            layer = resolve_branch_from_root(root, sel.active_path)
        if layer is not None:
            return layer, sel.active_path
    active_paths = find_layer_paths(root, view_layer.active_layer_collection)
    if active_paths:
        return view_layer.active_layer_collection, active_paths[0]
    return root, append_path("", root.collection)


def select_for_context_menu(context, target_path: str) -> bool:
    """Select the right-clicked row unless it is already part of a multi-selection."""
    if not target_path or resolve_branch(context, target_path) is None:
        return False
    sel = selection_state(context)
    if target_path not in sel.selected_paths:
        sel.select_single(target_path)
    else:
        sel.active_path = target_path
    return True


def prune_session_state(context, *, live_scene_uids: Iterable[int] | None = None) -> None:
    """Prune stale expansion and selection paths for the current view layer."""
    prune_session_branches(context, live_scene_uids=live_scene_uids)
    view_layer = context.view_layer
    if view_layer is None:
        return
    root = view_layer.layer_collection
    sel = selection_state(context)
    if sel.selected_paths:
        sel.prune_selection(
            [p for p in tuple(sel.selected_paths) if resolve_branch_from_root(root, p) is not None]
        )


def reset_session_state() -> None:
    """Clear cached popup and path state on file load or feature teardown."""
    for drag in DRAGS.values():
        drag.clear()
    DRAGS.clear()
    BROWSERS.clear()
    for selected in SELECTIONS.values():
        selected.clear_selection()
    SELECTIONS.clear()
    for expanded in EXPANDED_BRANCHES.values():
        expanded.clear()
    EXPANDED_BRANCHES.clear()


def load_post(_filepath) -> None:
    reset_session_state()


def register() -> None:
    from bpy.app.handlers import load_post as handlers, persistent

    if load_post not in handlers:
        handlers.append(persistent(load_post))


def unregister() -> None:
    from bpy.app.handlers import load_post as handlers

    if load_post in handlers:
        handlers.remove(load_post)
    reset_session_state()
