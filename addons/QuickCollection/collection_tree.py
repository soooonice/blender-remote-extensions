# SPDX-License-Identifier: GPL-3.0-or-later
import math
import re
from functools import lru_cache


def append_path(path, collection):
    return f"{path}/{collection.session_uid}" if path else str(collection.session_uid)


def ancestor_paths(path: str) -> list[str]:
    """Return proper ancestors in root-to-parent order."""
    return [path[:index] for index, char in enumerate(path) if char == "/"]


def prune_redundant_descendants(paths) -> list[str]:
    """Keep the first occurrence of each path without a selected ancestor."""
    unique = dict.fromkeys(paths)
    return [
        path for path in unique
        if path and not any(parent in unique for parent in ancestor_paths(path))
    ]


def find_layer_paths(root_layer, target_layer) -> list[str]:
    """Find an exact LayerCollection branch or every branch of a Collection."""
    if target_layer is None:
        return []
    if hasattr(target_layer, "session_uid"):
        return find_collection_paths(root_layer, {target_layer.session_uid})
    return [path for layer, path in _layer_branches(root_layer) if layer == target_layer]


def find_collection_paths(root_layer, collection_uids) -> list[str]:
    """Find all branches for a group of Collection session UIDs in one traversal."""
    targets = set(collection_uids)
    if not targets:
        return []
    return [
        path for layer, path in _layer_branches(root_layer)
        if layer.collection.session_uid in targets
    ]


def _layer_branches(root):
    if root is None:
        return
    stack = [(root, append_path("", root.collection))]
    while stack:
        layer, path = stack.pop()
        yield layer, path
        for child in reversed(list(layer.children)):
            stack.append((child, append_path(path, child.collection)))


def resolve_branch_from_root(root, path):
    """Resolve a slash-separated session_uid path starting from a root LayerCollection."""
    if root is None or not path:
        return None
    root_uid, _, remaining = path.partition("/")
    if root_uid != str(root.collection.session_uid) or path.endswith("/"):
        return None
    layer = root
    for uid in remaining.split("/") if remaining else ():
        layer = next(
            (child for child in layer.children if str(child.collection.session_uid) == uid),
            None,
        )
        if layer is None:
            return None
    return layer


def resolve_branch(context, path):
    """Resolve every parent edge in the current View Layer."""
    view_layer = context.view_layer
    if view_layer is None:
        return None
    return resolve_branch_from_root(view_layer.layer_collection, path)


def indexed_children(parent):
    return zip(parent.children, parent.collection_children, strict=True)


@lru_cache(maxsize=2048)
def natural_key(name):
    return tuple(
        int(part) if part.isdecimal() else part.casefold()
        for part in re.split(r"(\d+)", name)
    )


def ordered_children(parent):
    return [
        child
        for child, _ in sorted(
            indexed_children(parent),
            key=lambda item: (
                item[1].sort_index if item[1].sort_index >= 0 else math.inf,
                natural_key(item[0].name),
            ),
        )
    ]


def contains_collection(parent, target):
    pending = [parent]
    visited = set()
    while pending:
        collection = pending.pop()
        if collection == target:
            return True
        uid = collection.session_uid
        if uid not in visited:
            visited.add(uid)
            pending.extend(collection.children)
    return False


def tree_rows(root, expanded=None):
    """Yield (layer_collection, path, depth, has_children) in display order.

    When `expanded` is None, all levels are expanded.
    Otherwise, root (depth 0) always expands to show top-level collections,
    and deeper collections expand only when their path is present in `expanded`.
    """
    if root is None:
        return
    stack = [(root, append_path("", root.collection), 0)]
    while stack:
        layer, path, depth = stack.pop()
        has_children = bool(layer.children)
        yield layer, path, depth, has_children
        if not has_children:
            continue
        if expanded is not None and depth > 0 and path not in expanded:
            continue
        branches = {child.collection.session_uid: child for child in layer.children}
        for child in reversed(ordered_children(layer.collection)):
            branch = branches.get(child.session_uid)
            if branch is not None:
                stack.append((branch, append_path(path, child), depth + 1))


def descendant_branch_paths(layer, path):
    """Yield `path` and all descendant paths that have child collections."""
    stack = [(layer, path)]
    while stack:
        current, current_path = stack.pop()
        if not current.children:
            continue
        yield current_path
        for child in current.children:
            stack.append((child, append_path(current_path, child.collection)))


def is_branch_or_descendant(path: str, prefix: str) -> bool:
    """Return True if `path` equals `prefix` or is a descendant branch of `prefix`."""
    return bool(prefix) and (path == prefix or path.startswith(prefix + "/"))


def is_editable_data(data) -> bool:
    """Return True when a Blender ID can be safely modified in place."""
    return data is not None and bool(data.is_editable) and not bool(data.override_library)


def is_editable_non_root_branch(context, path: str) -> bool:
    """Return True if `path` is a non-root branch whose collection and parent are editable."""
    if "/" not in path:
        return False
    layer = resolve_branch(context, path)
    if layer is None or not is_editable_data(layer.collection):
        return False
    parent = resolve_branch(context, path.rpartition("/")[0])
    return parent is not None and is_editable_data(parent.collection)


def layer_display_name(layer, root=None) -> str:
    """Return the localized Scene Collection label for root, or the collection's name."""
    if root is not None and layer == root:
        try:
            from bpy.app.translations import pgettext_iface
            return pgettext_iface("Scene Collection")
        except ImportError:
            return "Scene Collection"
    return layer.collection.name


def remap_branch_path(path: str, old_path: str, new_path: str) -> str:
    """Replace a branch prefix, respecting the boundaries of path components."""
    if old_path and new_path and is_branch_or_descendant(path, old_path):
        return new_path + path[len(old_path):]
    return path


def remap_expanded_paths(expanded, old_path, new_path):
    """Remap expanded branch paths after a collection moves to a new parent."""
    if not expanded or not old_path or not new_path or old_path == new_path:
        return
    remapped = {remap_branch_path(entry, old_path, new_path) for entry in expanded}
    expanded.clear()
    expanded.update(remapped)


def prune_expanded_paths(root, expanded):
    """Drop expanded paths that no longer exist or have no child collections."""
    if not expanded or root is None:
        return
    stale = [
        entry
        for entry in expanded
        if (layer := resolve_branch_from_root(root, entry)) is None or not layer.children
    ]
    if stale:
        expanded.difference_update(stale)
