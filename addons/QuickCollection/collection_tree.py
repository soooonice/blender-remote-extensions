import math
import re
from functools import lru_cache

def append_path(path, collection):
    return f"{path}/{collection.session_uid}" if path else str(collection.session_uid)


def resolve_branch(context, path):
    """Resolve every parent edge in the current View Layer."""
    layer = context.view_layer.layer_collection
    root_uid, _, remaining = path.partition("/")
    if root_uid != str(layer.collection.session_uid):
        return None
    for uid in remaining.split("/") if remaining else ():
        layer = next((child for child in layer.children
                      if str(child.collection.session_uid) == uid), None)
        if layer is None:
            return None
    return layer


def indexed_children(parent):
    return zip(parent.children, parent.collection_children, strict=True)


@lru_cache(maxsize=2048)
def natural_key(name):
    return [int(part) if part.isdecimal() else part.casefold()
            for part in re.split(r"(\d+)", name)]


def ordered_children(parent):
    return [child for child, link in sorted(
        indexed_children(parent),
        key=lambda item: (item[1].sort_index if item[1].sort_index >= 0 else math.inf,
                          natural_key(item[0].name)))]


def contains_collection(parent, target):
    pending = [parent]
    visited = set()
    while pending:
        collection = pending.pop()
        if collection == target:
            return True
        if collection.session_uid not in visited:
            visited.add(collection.session_uid)
            pending.extend(collection.children)
    return False


def tree_rows(root):
    stack = [(root, str(root.collection.session_uid), 0)]
    while stack:
        layer, path, depth = stack.pop()
        yield layer, path, depth
        if not layer.children:
            continue
        branches = {child.collection.session_uid: child for child in layer.children}
        for child in reversed(ordered_children(layer.collection)):
            branch = branches.get(child.session_uid)
            if branch is not None:
                stack.append((branch, append_path(path, child), depth + 1))



