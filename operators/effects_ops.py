"""
Effects operators: add a blood-splatter Alembic timed to the rig's animation.
"""

import glob
import os
import traceback

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, StringProperty
from bpy.types import Operator
from bpy_extras.io_utils import ImportHelper

from ..core.utils import get_object_by_name

EFFECTS_COLLECTION = "RBXMonkey Effects"
_FOLLOW_BONES = ("Torso", "UpperTorso", "LowerTorso", "HumanoidRootPart")


def _addon_prefs(context):
    package = (__package__ or "").rsplit(".", 1)[0]
    addon = context.preferences.addons.get(package)
    return getattr(addon, "preferences", None) if addon else None


def _target_armature(context):
    settings = getattr(context.scene, "rbx_anim_settings", None)
    name = settings.rbx_anim_armature if settings else None
    ao = get_object_by_name(name, context.scene) if name else None
    if ao is not None and ao.type == "ARMATURE":
        return ao
    active = context.view_layer.objects.active
    return active if active is not None and active.type == "ARMATURE" else None


def _iter_fcurves(idblock):
    ad = idblock.animation_data
    action = ad.action if ad else None
    if action is None:
        return []
    if hasattr(action, "fcurves"):
        return list(action.fcurves)
    curves = []
    for layer in action.layers:
        for strip in layer.strips:
            for bag in strip.channelbags:
                curves.extend(bag.fcurves)
    return curves


def _set_interpolation(idblock, data_path, interpolation):
    for fc in _iter_fcurves(idblock):
        if fc.data_path == data_path:
            for kp in fc.keyframe_points:
                kp.interpolation = interpolation
            fc.extrapolation = "CONSTANT"


def _cache_sample(obj, cache, frame):
    """(vertex count, bounding box) of ``obj`` at Alembic frame ``frame``."""
    cache.frame = frame
    depsgraph = bpy.context.evaluated_depsgraph_get()
    depsgraph.update()
    ev = obj.evaluated_get(depsgraph)
    mesh = ev.to_mesh()
    count = len(mesh.vertices) if mesh else 0
    box = tuple(round(v, 3) for corner in (ev.bound_box[0], ev.bound_box[6]) for v in corner)
    ev.to_mesh_clear()
    return count, box


def _detect_cache_range(obj, cache, limit=6000):
    """First Alembic frame where the blood exists, and the frame where it stops moving."""
    was_override, was_frame = cache.override_frame, cache.frame
    cache.override_frame = True
    try:
        start = None
        for f in range(1, limit, 10):
            if _cache_sample(obj, cache, f)[0] > 0:
                start = f
                break
        if start is None:
            return None
        for f in range(start - 1, max(0, start - 10), -1):
            if _cache_sample(obj, cache, f)[0] == 0:
                break
            start = f
        end, still, last = start, 0, None
        for f in range(start, limit, 50):
            sample = _cache_sample(obj, cache, f)
            if sample == last:
                still += 1
                if still >= 3:
                    break
            else:
                still, end = 0, f
            last = sample
        return float(start), float(max(end, start + 1))
    finally:
        cache.override_frame, cache.frame = was_override, was_frame


def _find_material_blend(abc_path, explicit, material_name):
    """The .blend to take the material from: explicit path, else one next to the .abc."""
    if explicit and os.path.isfile(bpy.path.abspath(explicit)):
        return bpy.path.abspath(explicit)
    for candidate in sorted(glob.glob(os.path.join(os.path.dirname(abc_path), "*.blend"))):
        try:
            with bpy.data.libraries.load(candidate, link=False) as (src, _dst):
                if material_name in src.materials:
                    return candidate
        except Exception:
            continue
    return None


def _append_material(blend_path, name):
    existing = bpy.data.materials.get(name)
    if existing is not None and existing.library is None:
        return existing
    before = set(bpy.data.materials)
    with bpy.data.libraries.load(blend_path, link=False) as (src, dst):
        if name not in src.materials:
            return None
        dst.materials = [name]
    added = [m for m in bpy.data.materials if m not in before]
    return added[0] if added else bpy.data.materials.get(name)


def _effects_collection(scene):
    coll = bpy.data.collections.get(EFFECTS_COLLECTION)
    if coll is None:
        coll = bpy.data.collections.new(EFFECTS_COLLECTION)
    if coll.name not in scene.collection.children:
        scene.collection.children.link(coll)
    return coll


class OBJECT_OT_AddBlood(Operator, ImportHelper):
    bl_label = "Add Blood"
    bl_idname = "object.rbxanims_add_blood"
    bl_description = (
        "Import a blood-splatter Alembic (.abc), time it to the rig's current animation "
        "and make it follow the rig. The frame range is not changed"
    )
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".abc"
    filter_glob: StringProperty(default="*.abc", options={"HIDDEN"})

    timing: EnumProperty(
        name="Timing",
        items=[
            ("ANIMATION", "Whole Animation", "The splash plays from the animation's first frame to its last"),
            ("FROM_CURRENT", "From Current Frame", "The splash starts at the current frame and ends with the animation"),
        ],
        default="ANIMATION",
    )
    cache_start: FloatProperty(
        name="Cache Start", default=0.0, min=0.0,
        description="Alembic frame the splash starts from (0 = detect the first frame with blood)",
    )
    cache_end: FloatProperty(
        name="Cache End", default=0.0, min=0.0,
        description="Alembic frame the splash ends on (0 = detect where the blood stops moving)",
    )
    follow_bone: StringProperty(
        name="Follow Bone", default="",
        description="Bone the blood follows (empty = Torso / UpperTorso / HumanoidRootPart)",
    )
    follow_rotation: BoolProperty(
        name="Follow Rotation", default=False,
        description="Also rotate with the bone (otherwise only its location is followed)",
    )
    scale: FloatProperty(name="Scale", default=1.0, min=0.001, description="Size of the blood")
    material_blend: StringProperty(
        name="Material .blend", subtype="FILE_PATH", default="",
        description="The .blend that holds the blood material (empty = a .blend next to the .abc)",
    )
    material_name: StringProperty(name="Material", default="blood mat")
    keep_helpers: BoolProperty(
        name="Keep Helper Objects", default=False,
        description="Keep the simulation's emitter spheres and force empties from the .abc",
    )

    @classmethod
    def poll(cls, context):
        ao = _target_armature(context)
        return bool(ao and ao.animation_data and ao.animation_data.action)

    def invoke(self, context, event):
        prefs = _addon_prefs(context)
        if prefs is not None:
            if getattr(prefs, "blood_abc_path", "") and os.path.isfile(prefs.blood_abc_path):
                self.filepath = prefs.blood_abc_path
            if not self.material_blend and getattr(prefs, "blood_material_blend", ""):
                self.material_blend = prefs.blood_material_blend
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def draw(self, context):
        layout = self.layout
        ao = _target_armature(context)
        action = ao.animation_data.action if ao and ao.animation_data else None
        layout.label(text=f"Rig: {ao.name if ao else 'none'}", icon="ARMATURE_DATA")
        layout.label(text=f"Animation: {action.name if action else 'none'}", icon="ACTION")
        layout.prop(self, "timing")
        col = layout.column(align=True)
        col.prop(self, "cache_start")
        col.prop(self, "cache_end")
        if ao is not None:
            layout.prop_search(self, "follow_bone", ao.data, "bones")
        else:
            layout.prop(self, "follow_bone")
        layout.prop(self, "follow_rotation")
        layout.prop(self, "scale")
        layout.prop(self, "material_name")
        layout.prop(self, "material_blend")
        layout.prop(self, "keep_helpers")

    def execute(self, context):
        scene = context.scene
        ao = _target_armature(context)
        action = ao.animation_data.action if ao and ao.animation_data else None
        if ao is None or action is None:
            self.report({"ERROR"}, "Select a rig with an animation first.")
            return {"CANCELLED"}
        path = bpy.path.abspath(self.filepath)
        if not path.lower().endswith(".abc") or not os.path.isfile(path):
            self.report({"ERROR"}, "Choose an Alembic (.abc) file.")
            return {"CANCELLED"}

        prev_active = context.view_layer.objects.active
        prev_mode = ao.mode
        if prev_mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        user_frames = (scene.frame_start, scene.frame_end, scene.frame_current)
        try:
            before = set(bpy.data.objects)
            bpy.ops.wm.alembic_import(filepath=path, set_frame_range=False, as_background_job=False)
            new_objects = [o for o in bpy.data.objects if o not in before]
            if not new_objects:
                self.report({"ERROR"}, "Nothing was imported from that .abc.")
                return {"CANCELLED"}

            caches = [
                (o, m.cache_file)
                for o in new_objects
                for m in o.modifiers
                if m.type == "MESH_SEQUENCE_CACHE" and m.cache_file and o.type == "MESH"
            ]
            if not caches:
                self.report({"ERROR"}, "That .abc has no animated mesh.")
                return {"CANCELLED"}
            cache = caches[0][1]

            # The blood is the animated mesh with the most geometry once the splash has formed.
            if len(caches) > 1:
                cache.override_frame = True
                sizes = []
                for o, _ in caches:
                    sizes.append((max(_cache_sample(o, cache, f)[0] for f in (100, 500, 1000)), o))
                cache.override_frame = False
                blood = max(sizes, key=lambda item: item[0])[1]
            else:
                blood = caches[0][0]

            if not self.keep_helpers:
                for o in new_objects:
                    if o is not blood:
                        bpy.data.objects.remove(o, do_unlink=True)
                new_objects = [blood]

            # Cache time range (auto-detected unless given).
            start_c, end_c = self.cache_start, self.cache_end
            if start_c <= 0 or end_c <= 0:
                detected = _detect_cache_range(blood, cache)
                if detected is None:
                    self.report({"ERROR"}, "The blood mesh is empty on every frame of that .abc.")
                    return {"CANCELLED"}
                start_c = start_c if start_c > 0 else detected[0]
                end_c = end_c if end_c > 0 else detected[1]

            # Scene frames to map onto: the rig's animation.
            a_start, a_end = (float(v) for v in action.frame_range)
            s_start = float(user_frames[2]) if self.timing == "FROM_CURRENT" else a_start
            s_end = a_end if a_end > s_start else s_start + 1.0

            # Key the cache time: starts with the animation, ends with it.
            cache.override_frame = True
            cache.frame = start_c
            cache.keyframe_insert("frame", frame=s_start)
            cache.frame = end_c
            cache.keyframe_insert("frame", frame=s_end)
            _set_interpolation(cache, "frame", "LINEAR")

            # Hidden before the splash starts.
            for prop in ("hide_viewport", "hide_render"):
                setattr(blood, prop, True)
                blood.keyframe_insert(prop, frame=s_start - 1)
                setattr(blood, prop, False)
                blood.keyframe_insert(prop, frame=s_start)
                _set_interpolation(blood, prop, "CONSTANT")

            # Follow the rig.
            bone = self.follow_bone if self.follow_bone in ao.data.bones else next(
                (b for b in _FOLLOW_BONES if b in ao.data.bones), ""
            )
            blood.location = (0.0, 0.0, 0.0)
            blood.scale = (self.scale,) * 3
            loc = blood.constraints.new("COPY_LOCATION")
            loc.name = "Follow Rig"
            loc.target = ao
            loc.subtarget = bone
            if self.follow_rotation:
                rot = blood.constraints.new("COPY_ROTATION")
                rot.name = "Follow Rig Rotation"
                rot.target = ao
                rot.subtarget = bone

            # Material.
            material_note = ""
            blend = _find_material_blend(path, self.material_blend, self.material_name)
            material = _append_material(blend, self.material_name) if blend else None
            if material is not None:
                blood.data.materials.clear()
                blood.data.materials.append(material)
            else:
                material_note = f" Material '{self.material_name}' not found, so none was added."

            # Tidy up: own collection, readable names.
            coll = _effects_collection(scene)
            for o in new_objects:
                for c in list(o.users_collection):
                    c.objects.unlink(o)
                coll.objects.link(o)
            blood.name = f"Blood_{action.name}"
            cache.name = f"Blood_{action.name}.abc"

            prefs = _addon_prefs(context)
            if prefs is not None:
                prefs.blood_abc_path = path
                if blend:
                    prefs.blood_material_blend = blend
        except Exception as exc:
            traceback.print_exc()
            self.report({"ERROR"}, f"Adding blood failed: {exc}")
            return {"CANCELLED"}
        finally:
            scene.frame_start, scene.frame_end = user_frames[0], user_frames[1]
            scene.frame_set(user_frames[2])
            if prev_active is not None:
                context.view_layer.objects.active = prev_active
            if prev_mode != "OBJECT" and context.view_layer.objects.active is ao:
                try:
                    bpy.ops.object.mode_set(mode=prev_mode)
                except Exception:
                    pass

        self.report(
            {"INFO"},
            f"Added {blood.name}: cache frames {start_c:g}-{end_c:g} over scene frames "
            f"{s_start:g}-{s_end:g}, following '{bone or ao.name}'.{material_note}",
        )
        return {"FINISHED"}
