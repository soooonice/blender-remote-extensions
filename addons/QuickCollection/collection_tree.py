# SPDX-License-Identifier: GPL-3.0-or-later
import math
import re
from functools import lru_cache


def append_path(path, collection):
    return f"{path}/{collection.session_uid}" if path else str(collection.session_uid)


def resolve_branch_from_root(root, path):
    """Resolve a slash-separated session_uid path starting from a root LayerCollection."""
    if root is None or not path:
        return None
    root_uid, _, remaining = path.partition("/")
    if root_uid != str(root.collection.session_uid):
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
    stack = [(root, str(root.collection.session_uid), 0)]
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


def remap_expanded_paths(expanded, old_path, new_path):
    """Remap expanded branch paths after a collection moves to a new parent."""
    if not expanded or not old_path or old_path == new_path:
        return
    prefix = old_path + "/"
    remapped = {
        new_path if entry == old_path else (
            new_path + entry[len(old_path):] if entry.startswith(prefix) else entry
        )
        for entry in expanded
    }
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
