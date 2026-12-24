"""
Effects > Add Weapon: import a weapon model (OBJ, FBX, glTF, STL, PLY, USD,
Alembic or Roblox .rbxm) and hold it in the rig's right hand.

The weapon is gathered under one Empty ("Weapon_<name>") whose origin is the
weapon's grip.  The Empty has a Child Of constraint on the hand bone with an
identity inverse, so its own Location / Rotation / Scale are the offset from
the hand and can be tweaked after import.

Grip conventions (Roblox space, a "hand frame" whose -Y runs down the arm
toward the fingers and whose -Z is the arm's front):
  * the hand frame is the hand part's CFrame moved to the bottom of the part
    (R6 "Right Arm": y = -1, R15 "RightHand": its bottom face);
  * a weapon's `_grip`-style attachment is matched to that frame as-is
    (muzzle along -Y, top of the gun along -Z, as gun frameworks author it);
  * a Tool's Handle + Tool.Grip, or a "RightGripAttachment", follow Roblox's
    RightGrip weld (attachment rotated -90 deg about X), so they are turned
    back by +90 deg about X;
  * anything without grip data is aimed by its longest axis, muzzle at the
    slimmer end, and gripped a third of the way from the rear.
"""

import math
import os
import traceback

import bpy
import numpy as np
from bpy.props import EnumProperty, FloatProperty, StringProperty
from bpy.types import Operator
from bpy_extras.io_utils import ImportHelper, axis_conversion
from mathutils import Matrix, Vector

from .effects_ops import _effects_collection, _target_armature

# extension -> (operator path, extra kwargs)
_IMPORTERS = {
    ".obj": ("wm.obj_import", {}),
    ".fbx": ("import_scene.fbx", {}),
    ".gltf": ("import_scene.gltf", {}),
    ".glb": ("import_scene.gltf", {}),
    ".stl": ("wm.stl_import", {}),
    ".ply": ("wm.ply_import", {}),
    ".usd": ("wm.usd_import", {}),
    ".usda": ("wm.usd_import", {}),
    ".usdc": ("wm.usd_import", {}),
    ".usdz": ("wm.usd_import", {}),
    ".abc": ("wm.alembic_import", {"set_frame_range": False, "as_background_job": False}),
    ".dae": ("wm.collada_import", {}),  # only on Blender builds that still ship Collada
    ".x3d": ("import_scene.x3d", {}),
    ".wrl": ("import_scene.x3d", {}),
}
_ROBLOX_EXTS = {".rbxm", ".rbxmx"}
WEAPON_EXTENSIONS = tuple(sorted(set(_IMPORTERS) | _ROBLOX_EXTS))

_T2B = axis_conversion(from_forward="Z", from_up="Y", to_forward="-Y", to_up="Z").to_4x4()
_GRIP_WELD_FIX = Matrix.Rotation(math.radians(90.0), 4, "X")

_HAND_BONES = ("RightHand", "Right Arm", "RightLowerArm", "RightUpperArm")
_AXES = {
    "X": Vector((1, 0, 0)), "NEG_X": Vector((-1, 0, 0)),
    "Y": Vector((0, 1, 0)), "NEG_Y": Vector((0, -1, 0)),
    "Z": Vector((0, 0, 1)), "NEG_Z": Vector((0, 0, -1)),
}


def _cf_to_matrix(cf):
    m = Matrix.Translation((cf[0], cf[1], cf[2]))
    m[0][0:3] = cf[3:6]
    m[1][0:3] = cf[6:9]
    m[2][0:3] = cf[9:12]
    return m


def _default_hand_bone(armature):
    bones = armature.data.bones
    for name in _HAND_BONES:
        if name in bones:
            return name
    for b in bones:
        low = b.name.lower()
        if "right" in low and ("hand" in low or "arm" in low):
            return b.name
    return bones[0].name if len(bones) else ""


def _world_verts(objs):
    chunks = []
    for obj in objs:
        if obj.type != "MESH" or not obj.data.vertices:
            continue
        n = len(obj.data.vertices)
        co = np.empty(n * 3, dtype=np.float64)
        obj.data.vertices.foreach_get("co", co)
        co = co.reshape(n, 3)
        mw = np.array(obj.matrix_world, dtype=np.float64)
        chunks.append(co @ mw[:3, :3].T + mw[:3, 3])
    return np.concatenate(chunks) if chunks else np.zeros((0, 3))


def _bone_part_basis(armature, bone_name):
    """Bone-space matrix of the Roblox part frame (Part = bone · nice⁻¹ · C1⁻¹).

    Returns None for bones that are not RBXMonkey Motor6D bones."""
    bone = armature.data.bones.get(bone_name)
    if bone is None or "nicetransform" not in bone or "transform1" not in bone:
        return None
    return Matrix(bone["nicetransform"]).inverted() @ Matrix(bone["transform1"]).inverted()


def _hand_grip_offset(context, armature, bone_name, part_basis):
    """Y offset (Roblox studs, part-local) of the bottom of the hand part."""
    pb = armature.pose.bones[bone_name]
    part_world = armature.matrix_world @ pb.matrix @ part_basis
    inv = np.array(part_world.inverted(), dtype=np.float64)
    meshes = []
    for obj in context.scene.objects:
        if obj.type != "MESH":
            continue
        base = obj.name.split(".")[0]
        on_bone = obj.parent == armature and obj.parent_bone == bone_name
        on_bone = on_bone or any(
            getattr(c, "target", None) == armature and getattr(c, "subtarget", "") == bone_name
            for c in obj.constraints
        )
        if on_bone or base == bone_name:
            meshes.append(obj)
    deps = context.evaluated_depsgraph_get()
    best = None
    for obj in meshes:
        ev = obj.evaluated_get(deps)
        verts = _world_verts([ev])
        if not len(verts):
            continue
        local = verts @ inv[:3, :3].T + inv[:3, 3]
        # Only trust meshes that actually sit on this part.
        if np.abs(local[:, [0, 2]]).max() > 3.0:
            continue
        low = float(local[:, 1].min())
        best = low if best is None else min(best, low)
    if best is not None:
        return best
    return -1.0 if bone_name == "Right Arm" else -0.15


def _guess_grip_frame(objs, forward_axis):
    """Blender-space grip frame for a model without grip data."""
    verts = _world_verts(objs)
    if not len(verts):
        return Matrix.Identity(4), "no geometry; placed at its origin"
    lo, hi = verts.min(axis=0), verts.max(axis=0)
    ext = hi - lo
    if forward_axis != "AUTO":
        fwd = _AXES[forward_axis].copy()
        note = "aimed along the chosen axis"
    else:
        ax = int(np.argmax(ext))
        along = verts[:, ax]
        others = [i for i in range(3) if i != ax]
        def end_size(mask):
            # Largest cross-section dimension of the very tip of each end: the
            # rear (pistol grip, stock, sword guard) sticks out further than
            # the muzzle or blade tip.  Only the outermost few percent is used
            # so a front foregrip or pump doesn't count as "rear".
            pts = verts[mask][:, others]
            return float((pts.max(axis=0) - pts.min(axis=0)).max())

        for frac in (0.03, 0.06, 0.12, 0.25):
            slab = frac * ext[ax]
            m_lo = along <= lo[ax] + slab
            m_hi = along >= hi[ax] - slab
            if m_lo.sum() >= 3 and m_hi.sum() >= 3:
                break
        a_lo = end_size(m_lo) if m_lo.sum() >= 2 else 0.0
        a_hi = end_size(m_hi) if m_hi.sum() >= 2 else 0.0
        fwd = Vector((0, 0, 0))
        fwd[ax] = 1.0 if a_hi <= a_lo else -1.0  # muzzle = slimmer end
        note = "aimed by its longest axis (muzzle at the slimmer end)"
    # Top of the weapon: world +Z unless the weapon points up/down.
    up = Vector((0, 0, 1)) if abs(fwd.z) < 0.9 else Vector((0, 1, 0))
    up = (up - fwd * up.dot(fwd)).normalized()
    # Grip a third of the way from the rear, centred across the weapon.
    centre = Vector(((lo + hi) / 2.0).tolist())
    proj = verts @ np.array(fwd)
    rear, front = float(proj.min()), float(proj.max())
    grip_t = rear + (front - rear) / 3.0
    origin = centre + fwd * (grip_t - centre.dot(fwd))
    y = -fwd
    z = -up
    x = y.cross(z)
    m = Matrix((x, y, z)).transposed().to_4x4()
    m.translation = origin
    return m, note


def _rbxm_grip(path):
    """(grip frame in Blender space, description) from a .rbxm, or (None, '')."""
    from ..core import rbxm as rbxm_mod

    with open(path, "rb") as f:
        data = f.read()
    instances, _roots = rbxm_mod._parse_chunks(data)
    by_ref = instances

    def part_cf(inst):
        cf = inst.props.get("CFrame")
        return _cf_to_matrix(cf) if cf else None

    attachments = [i for i in instances.values() if i.class_name == "Attachment"]

    def find_att(pred):
        for att in attachments:
            if pred((att.name or "").lower()):
                parent = by_ref.get(att.parent)
                if parent is None or att.props.get("CFrame") is None:
                    continue
                pcf = part_cf(parent)
                if pcf is not None:
                    return att, pcf @ _cf_to_matrix(att.props["CFrame"])
        return None, None

    att, g = find_att(lambda n: n == "rightgripattachment")
    if g is not None:
        return _T2B @ g @ _GRIP_WELD_FIX, f"'{att.name}' attachment"
    for tool_ref, inst in instances.items():
        if inst.class_name != "Tool":
            continue
        handle = next(
            (c for c in instances.values() if c.parent == tool_ref and c.name == "Handle"), None
        )
        hcf = part_cf(handle) if handle is not None else None
        if hcf is not None:
            grip = inst.props.get("Grip")
            gm = _cf_to_matrix(grip) if grip else Matrix.Identity(4)
            return _T2B @ hcf @ gm @ _GRIP_WELD_FIX, "Tool Handle and Grip"
    att, g = find_att(lambda n: "grip" in n)
    if g is not None:
        return _T2B @ g, f"'{att.name}' attachment"
    return None, ""


def _rbxm_transparent_refs(path):
    from ..core import rbxm as rbxm_mod

    with open(path, "rb") as f:
        parsed = rbxm_mod.parse_rbxm(f.read())
    refs = set()
    for entry in parsed.get("partAux") or []:
        if float(entry.get("transparency") or 0.0) >= 0.999:
            refs.add(entry.get("inst_ref"))
    return refs, parsed


class OBJECT_OT_AddWeapon(Operator, ImportHelper):
    """Import a weapon model and hold it in the target rig's right hand"""

    bl_idname = "object.rbxanims_add_weapon"
    bl_label = "Add Weapon"
    bl_description = (
        "Import a weapon (.obj, .fbx, .gltf/.glb, .stl, .ply, .usd, .abc or Roblox .rbxm/.rbxmx) "
        "and constrain it to the target rig's right hand"
    )
    bl_options = {"REGISTER", "UNDO"}

    filter_glob: StringProperty(
        default=";".join("*" + e for e in WEAPON_EXTENSIONS), options={"HIDDEN"}
    )
    hand_bone: StringProperty(
        name="Hand Bone",
        description="Bone the weapon is held by (Right Arm on R6, RightHand on R15)",
    )
    forward_axis: EnumProperty(
        name="Aim",
        description="Which way the weapon's muzzle/tip points in the imported file",
        items=[
            ("AUTO", "Auto", "Use the file's grip attachment if it has one, otherwise the longest axis"),
            ("X", "+X", ""), ("NEG_X", "-X", ""),
            ("Y", "+Y", ""), ("NEG_Y", "-Y", ""),
            ("Z", "+Z", ""), ("NEG_Z", "-Z", ""),
        ],
        default="AUTO",
    )
    scale: FloatProperty(
        name="Scale",
        description="Scale of the weapon (Roblox exports are already in studs, so 1.0)",
        default=1.0, min=0.0001, soft_max=100.0,
    )

    @classmethod
    def poll(cls, context):
        return _target_armature(context) is not None

    def invoke(self, context, event):
        arm = _target_armature(context)
        if arm is not None and self.hand_bone not in arm.data.bones:
            self.hand_bone = _default_hand_bone(arm)
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        arm = _target_armature(context)
        box = layout.box()
        if arm is not None:
            box.label(text=f"Rig: {arm.name}", icon="ARMATURE_DATA")
            box.prop_search(self, "hand_bone", arm.data, "bones")
        box.prop(self, "forward_axis")
        box.prop(self, "scale")
        col = layout.column(align=True)
        col.scale_y = 0.8
        col.label(text="Move/rotate the Weapon_ empty")
        col.label(text="afterwards to fine-tune the grip.")

    # ------------------------------------------------------------------
    def _import_generic(self, context, path, ext):
        op_path, kwargs = _IMPORTERS[ext]
        mod_name, op_name = op_path.split(".")
        op = getattr(getattr(bpy.ops, mod_name), op_name)
        try:
            op.get_rna_type()
        except (AttributeError, KeyError):
            raise RuntimeError(f"This Blender build can't import {ext} files")
        before = set(bpy.data.objects)
        before_scenes = set(bpy.data.scenes)
        op(filepath=path, **kwargs)
        new = [o for o in bpy.data.objects if o not in before]
        # glTF/USD files with several scenes make extra Blender scenes; keep
        # only what landed in the current scene and drop the rest.
        extra_scenes = [s for s in bpy.data.scenes if s not in before_scenes]
        if extra_scenes:
            here = set(context.scene.objects)
            for o in [o for o in new if o not in here]:
                bpy.data.objects.remove(o, do_unlink=True)
            for s in extra_scenes:
                if s != context.scene:
                    bpy.data.scenes.remove(s)
            new = [o for o in bpy.data.objects if o not in before]
        return new

    def _import_rbxm(self, context, path):
        """Import through RBXMonkey's own .rbxm importer, then strip the rig scaffolding."""
        transparent, parsed = _rbxm_transparent_refs(path)
        settings = getattr(context.scene, "rbx_anim_settings", None)
        prev_target = settings.rbx_anim_armature if settings else None
        before_objs = set(bpy.data.objects)
        before_colls = set(bpy.data.collections)
        try:
            res = bpy.ops.object.rbxanims_import_rbxm(filepath=path)
        finally:
            if settings is not None and prev_target:
                try:
                    settings.rbx_anim_armature = prev_target
                except TypeError:
                    pass
        new = [o for o in bpy.data.objects if o not in before_objs]
        if "FINISHED" not in res or not new:
            raise RuntimeError("The .rbxm import failed (are you logged in under Roblox Account?)")

        context.view_layer.update()
        meshes = [o for o in new if o.type == "MESH"]
        world = {o: o.matrix_world.copy() for o in meshes}
        for o in meshes:
            for c in list(o.constraints):
                o.constraints.remove(c)
            o.parent = None
            o.matrix_world = world[o]
        junk = [o for o in new if o.type != "MESH"]
        junk += [o for o in meshes if o.get("RBXInstRef") in transparent]
        keep = [o for o in meshes if o not in junk]
        for o in junk:
            data = o.data
            bpy.data.objects.remove(o, do_unlink=True)
            if data is not None and data.users == 0:
                if isinstance(data, bpy.types.Armature):
                    bpy.data.armatures.remove(data)
                elif isinstance(data, bpy.types.Mesh):
                    bpy.data.meshes.remove(data)
        new_colls = [c for c in bpy.data.collections if c not in before_colls]
        return keep, new_colls

    # ------------------------------------------------------------------
    def execute(self, context):
        arm = _target_armature(context)
        if arm is None:
            self.report({"ERROR"}, "Pick a target rig first (Armature Operations > Target)")
            return {"CANCELLED"}
        path = bpy.path.abspath(self.filepath)
        ext = os.path.splitext(path)[1].lower()
        if not os.path.isfile(path):
            self.report({"ERROR"}, "Choose a weapon file")
            return {"CANCELLED"}
        if ext not in _IMPORTERS and ext not in _ROBLOX_EXTS:
            self.report({"ERROR"}, f"Unsupported weapon file type: {ext}")
            return {"CANCELLED"}
        if self.hand_bone not in arm.data.bones:
            self.hand_bone = _default_hand_bone(arm)
        bone_name = self.hand_bone

        scene = context.scene
        view_layer = context.view_layer
        prev_active = view_layer.objects.active
        prev_selected = [o for o in context.selected_objects]
        prev_mode = context.mode
        if context.object is not None and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")

        new_colls = []
        try:
            grip_note = ""
            grip = None
            if ext in _ROBLOX_EXTS:
                if self.forward_axis == "AUTO":
                    grip, grip_note = _rbxm_grip(path)
                objs, new_colls = self._import_rbxm(context, path)
            else:
                objs = self._import_generic(context, path, ext)
            if not objs:
                self.report({"ERROR"}, "The file has no objects to use as a weapon")
                return {"CANCELLED"}
            context.view_layer.update()

            visible = [o for o in objs if o.type == "MESH"] or objs
            if grip is None:
                grip, grip_note = _guess_grip_frame(visible, self.forward_axis)

            name = bpy.path.display_name_from_filepath(path) or "Weapon"
            coll = _effects_collection(scene)
            root = bpy.data.objects.new(f"Weapon_{name}", None)
            root.empty_display_type = "ARROWS"
            root.empty_display_size = 0.5
            coll.objects.link(root)
            root.matrix_world = grip

            grip_inv = grip.inverted()
            new_set = set(objs)
            for o in objs:
                for c in list(o.users_collection):
                    c.objects.unlink(o)
                coll.objects.link(o)
                if o.parent is None or o.parent not in new_set:
                    mw = o.matrix_world.copy()
                    o.parent = root
                    o.matrix_parent_inverse = grip_inv
                    o.matrix_world = mw
            for c in new_colls:
                if not c.objects and not c.children:
                    bpy.data.collections.remove(c)

            # Hold it: Child Of on the hand bone, identity inverse, so the
            # empty's own transform is the offset in the hand's grip frame.
            part_basis = _bone_part_basis(arm, bone_name)
            if part_basis is not None:
                gy = _hand_grip_offset(context, arm, bone_name, part_basis)
                offset = part_basis @ Matrix.Translation((0.0, gy, 0.0))
            else:
                offset = Matrix.Identity(4)
            con = root.constraints.new("CHILD_OF")
            con.name = "Hold (Right Hand)"
            con.target = arm
            con.subtarget = bone_name
            con.inverse_matrix = Matrix.Identity(4)
            root.matrix_basis = offset @ Matrix.Scale(self.scale, 4)
            root["rbx_weapon_source"] = path

            bpy.ops.object.select_all(action="DESELECT")
            root.select_set(True)
            view_layer.objects.active = root
            self.report(
                {"INFO"},
                f"Added {root.name} to '{bone_name}' ({len(objs)} objects, grip from {grip_note or 'file'})",
            )
            prev_active = root
            prev_selected = [root]
            return {"FINISHED"}
        except Exception as exc:
            traceback.print_exc()
            self.report({"ERROR"}, f"Add Weapon failed: {exc}")
            return {"CANCELLED"}
        finally:
            try:
                for o in context.selected_objects:
                    o.select_set(False)
                for o in prev_selected:
                    if o.name in view_layer.objects:
                        o.select_set(True)
                if prev_active is not None and prev_active.name in view_layer.objects:
                    view_layer.objects.active = prev_active
                if prev_mode == "POSE" and prev_active is arm:
                    bpy.ops.object.mode_set(mode="POSE")
            except Exception:
                pass
