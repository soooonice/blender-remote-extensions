import bpy

def scene_collections(scene):
    found = {}
    def walk(col):
        if col.as_pointer() in found:
            return
        found[col.as_pointer()] = col
        for child in col.children:
            walk(child)
    walk(scene.collection)
    return tuple(found.values())

def layer_settings(scene):
    records = []
    flags = ('exclude', 'hide_viewport', 'holdout', 'indirect_only')
    def walk(vl, lc, path):
        path = path + (lc.collection.as_pointer(),)
        records.append((vl.name, path, {key: getattr(lc, key) for key in flags}))
        for child in lc.children:
            walk(vl, child, path)
    for vl in scene.view_layers:
        vl.update()
        walk(vl, vl.layer_collection, ())
    return records

def restore_layer_settings(scene, records, replacements):
    remap = {key: value.as_pointer() for key, value in replacements.items()}
    wanted = {(name, tuple(remap.get(key, key) for key in path)): flags
              for name, path, flags in records}
    def walk(vl, lc, path):
        path = path + (lc.collection.as_pointer(),)
        flags = wanted.get((vl.name, path))
        if flags:
            for key, value in flags.items():
                setattr(lc, key, value)
        for child in lc.children:
            walk(vl, child, path)
    for vl in scene.view_layers:
        vl.update()
        walk(vl, vl.layer_collection, ())

def make_scene_single_user(scene, obj, mode):
    if mode not in {'OBJECT', 'DATA', 'MATERIALS'}:
        raise ValueError('Invalid mode')
    if scene.library or scene.override_library:
        raise ValueError('Target scene must be local and editable')
    if scene.objects.get(obj.name) != obj:
        raise ValueError('The object is no longer linked to this scene')
    if obj.override_library:
        raise ValueError('Library override objects are not supported in this test')
    shared_object = obj.library is not None or any(other != scene for other in obj.users_scene)
    records = layer_settings(scene)
    created, rollback, memo = [], [], {}
    foreign = {c.as_pointer() for other in bpy.data.scenes if other != scene
               for c in scene_collections(other)} if shared_object else set()
    def link(collection, item):
        collection.link(item)
        rollback.append(lambda: collection.unlink(item))
    def unlink(collection, item):
        collection.unlink(item)
        rollback.append(lambda: collection.link(item))
    def isolate(col, inherited=False):
        if col.all_objects.get(obj.name) != obj:
            return col
        key = col.as_pointer()
        if key in memo:
            return memo[key]
        shared = inherited or key in foreign or col.library is not None or col.users > 1
        result = col.copy() if shared else col
        if result != col:
            created.append(result)
        memo[key] = result
        for child in tuple(result.children):
            replacement = isolate(child, shared)
            if replacement != child:
                link(result.children, replacement)
                unlink(result.children, child)
        return result
    clone = obj
    try:
        if shared_object:
            clone = obj.copy()
            created.append(clone)
        if mode in {'DATA', 'MATERIALS'} and clone.data is not None:
            original_data = clone.data
            if original_data.users > 1 or original_data.library:
                copied = original_data.copy()
                created.append(copied)
                rollback.append(lambda: setattr(clone, 'data', original_data))
                clone.data = copied
        if mode == 'MATERIALS':
            materials = {}
            for index, slot in enumerate(clone.material_slots):
                material = slot.material
                if material and (material.users > 1 or material.library):
                    key = material.as_pointer()
                    if key not in materials:
                        materials[key] = material.copy()
                        created.append(materials[key])
                    rollback.append(lambda i=index, m=material: setattr(clone.material_slots[i], 'material', m))
                    slot.material = materials[key]
        if shared_object:
            for child in tuple(scene.collection.children):
                replacement = isolate(child)
                if replacement != child:
                    link(scene.collection.children, replacement)
                    unlink(scene.collection.children, child)
            owners = [col for col in scene_collections(scene) if col.objects.get(obj.name) == obj]
            for col in owners:
                link(col.objects, clone)
            for col in owners:
                unlink(col.objects, obj)
            restore_layer_settings(scene, records, memo)
        return clone
    except Exception:
        # Reverse all membership/data changes before removing newly created IDs.
        errors = []
        for undo in reversed(rollback):
            try:
                undo()
            except Exception as error:
                errors.append(str(error))
        if not errors and created:
            bpy.data.batch_remove(ids=created)
        try:
            restore_layer_settings(scene, records, {})
        except Exception as error:
            errors.append(str(error))
        if errors:
            raise RuntimeError('Rollback incomplete: ' + '; '.join(errors))
        raise

