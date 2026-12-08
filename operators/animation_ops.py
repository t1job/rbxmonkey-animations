"""
Animation-related operators for baking and keyframe management.
"""

import json
import base64
import math
import os
import traceback
import zlib
import bpy
from bpy.types import Operator
from bpy_extras.io_utils import ExportHelper, ImportHelper
from bpy.props import StringProperty
from ..animation.serialization import (
    serialize,
    is_deform_bone_rig,
)
from ..animation.import_export import (
    get_mapping_error_bones,
    prepare_for_kf_map,
    copy_anim_state,
    apply_ao_transform,
)
from ..core.utils import get_scene_fps, set_scene_fps, get_object_by_name, object_exists


def _get_timeline_scene_for_armature(context_scene, armature):
    users_scenes = list(getattr(armature, "users_scene", []) or [])
    if not users_scenes:
        return context_scene
    named_scene = bpy.data.scenes.get("Scene")
    if named_scene and named_scene in users_scenes:
        return named_scene
    if context_scene in users_scenes:
        return context_scene
    return users_scenes[0]


def _serialize_with_armature_timeline(context_scene, armature):
    timeline_scene = _get_timeline_scene_for_armature(context_scene, armature)
    original_frame_start = int(context_scene.frame_start)
    original_frame_end = int(context_scene.frame_end)
    original_frame_step = int(getattr(context_scene, "frame_step", 1) or 1)
    changed_scene_timeline = timeline_scene is not context_scene

    if changed_scene_timeline:
        context_scene.frame_start = int(
            getattr(timeline_scene, "frame_start", original_frame_start)
        )
        context_scene.frame_end = int(
            getattr(timeline_scene, "frame_end", original_frame_end)
        )
        context_scene.frame_step = int(
            getattr(timeline_scene, "frame_step", original_frame_step) or 1
        )

    try:
        return serialize(armature)
    finally:
        if changed_scene_timeline:
            context_scene.frame_start = original_frame_start
            context_scene.frame_end = original_frame_end
            context_scene.frame_step = original_frame_step


class OBJECT_OT_ApplyTransform(bpy.types.Operator):
    bl_label = "Apply armature object transform to the root bone for each keyframe"
    bl_idname = "object.rbxanims_applytransform"
    bl_description = "Apply armature object transform to the root bone for each keyframe -- Must set a proper frame range first!"

    @classmethod
    def poll(cls, context):
        settings = getattr(bpy.context.scene, "rbx_anim_settings", None)
        armature_name = settings.rbx_anim_armature if settings else None
        grig = get_object_by_name(armature_name)
        return (
            grig
            and bpy.context.active_object
            and bpy.context.active_object.animation_data
        )

    def execute(self, context):
        if not bpy.context.scene.keying_sets.active:
            self.report({"ERROR"}, "There is no active keying set, this is required.")
            return {"FINISHED"}

        apply_ao_transform(bpy.context.view_layer.objects.active)

        return {"FINISHED"}


class OBJECT_OT_MapKeyframes(bpy.types.Operator):
    bl_label = "Map keyframes by bone name"
    bl_idname = "object.rbxanims_mapkeyframes"
    bl_description = "Map keyframes by bone name --- From a selected armature, maps data (using a new keyframe per frame) onto the generated rig by name. Set frame ranges first!"

    @classmethod
    def poll(cls, context):
        settings = getattr(bpy.context.scene, "rbx_anim_settings", None)
        armature_name = settings.rbx_anim_armature if settings else None
        grig = get_object_by_name(armature_name)
        return grig and bpy.context.active_object and bpy.context.active_object != grig

    def execute(self, context):
        settings = getattr(bpy.context.scene, "rbx_anim_settings", None)
        armature_name = settings.rbx_anim_armature if settings else None
        if not bpy.context.scene.keying_sets.active:
            self.report({"ERROR"}, "There is no active keying set, this is required.")
            return {"FINISHED"}

        ao_imp = bpy.context.view_layer.objects.active

        src_armature = get_object_by_name(armature_name)
        err_mappings = get_mapping_error_bones(src_armature, ao_imp)
        if len(err_mappings) > 0:
            self.report(
                {"ERROR"},
                "Cannot map rig, the following bones are missing from the source rig: {}.".format(
                    ", ".join(err_mappings)
                ),
            )
            return {"FINISHED"}

        prepare_for_kf_map()

        copy_anim_state(src_armature, ao_imp)

        return {"FINISHED"}


class OBJECT_OT_Bake(bpy.types.Operator):
    bl_label = "Bake"
    bl_idname = "object.rbxanims_bake"
    bl_description = "Bake animation for export to clipboard"

    @classmethod
    def poll(cls, context):
        # Allow baking if there's a selected armature
        settings = getattr(context.scene, "rbx_anim_settings", None)
        arm_name = settings.rbx_anim_armature if settings else None
        return (
            object_exists(arm_name, context.scene)
            and get_object_by_name(arm_name, context.scene).type == "ARMATURE"
        )

    def execute(self, context):
        try:
            desired_fps = get_scene_fps()
            set_scene_fps(desired_fps)

            settings = getattr(context.scene, "rbx_anim_settings", None)
            armature_name = settings.rbx_anim_armature if settings else None
            ao = get_object_by_name(armature_name)

            if ao.type != "ARMATURE":
                self.report(
                    {"ERROR"}, f"Selected object '{armature_name}' is not an armature"
                )
                return {"CANCELLED"}

            # Check if this is a deform bone rig or if deform bone serialization is forced
            force_deform = getattr(settings, "force_deform_bone_serialization", False)
            use_deform_bone_serialization = is_deform_bone_rig(ao) or force_deform

            serialized = _serialize_with_armature_timeline(context.scene, ao)
            if not serialized:
                self.report({"ERROR"}, "Failed to serialize animation")
                return {"CANCELLED"}

            encoded = json.dumps(serialized, separators=(",", ":"))
            compressed = zlib.compress(encoded.encode("utf-8"))
            b64_data = base64.b64encode(compressed).decode("utf-8")

            bpy.context.window_manager.clipboard = b64_data

            duration = serialized["t"]
            num_keyframes = len(serialized["kfs"])

            # Include information about the rig type in the report
            rig_type = (
                "Deform Bone Rig" if use_deform_bone_serialization else "Motor6D Rig"
            )
            self.report(
                {"INFO"},
                f"Baked {rig_type} animation data exported to clipboard "
                f"({num_keyframes} keyframes, {duration:.2f} seconds, {desired_fps} FPS).",
            )
        except Exception as e:
            self.report({"ERROR"}, f"Error during baking: {str(e)}")

        return {"FINISHED"}


class OBJECT_OT_Bake_File(Operator, ExportHelper):
    bl_label = "Bake to File"
    bl_idname = "object.rbxanims_bake_file"
    bl_description = "Bake animation for export to file"

    # ExportHelper mixin class uses this
    filename_ext = ".rbxanim"

    filter_glob: StringProperty(
        default="*.rbxanim",
        options={"HIDDEN"},
        maxlen=255,  # Max internal buffer length, longer would be clamped.
    )

    @classmethod
    def poll(cls, context):
        # Allow baking if there's a selected armature
        settings = getattr(context.scene, "rbx_anim_settings", None)
        arm_name = settings.rbx_anim_armature if settings else None
        return (
            object_exists(arm_name, context.scene)
            and get_object_by_name(arm_name, context.scene).type == "ARMATURE"
        )

    def execute(self, context):
        try:
            desired_fps = get_scene_fps()
            set_scene_fps(desired_fps)

            # Try to use the selected armature first
            settings = getattr(context.scene, "rbx_anim_settings", None)
            arm_name = settings.rbx_anim_armature if settings else None
            if arm_name and object_exists(arm_name, context.scene):
                armature = get_object_by_name(arm_name, context.scene)
                # Set as active object to ensure serialize() uses it
                bpy.context.view_layer.objects.active = armature
            else:
                # Fall back to active object
                armature = bpy.context.view_layer.objects.active

            if not armature or armature.type != "ARMATURE":
                self.report({"ERROR"}, "No valid armature selected")
                return {"CANCELLED"}

            # Check if this is a deform bone rig or if deform bone serialization is forced
            force_deform = getattr(settings, "force_deform_bone_serialization", False)
            use_deform_bone_serialization = is_deform_bone_rig(armature) or force_deform

            serialized = _serialize_with_armature_timeline(context.scene, armature)
            if not serialized:
                self.report({"ERROR"}, "Failed to serialize animation")
                return {"CANCELLED"}

            encoded = json.dumps(serialized, separators=(",", ":"))
            compressed_data = zlib.compress(encoded.encode(), 9)

            # Save to file using the provided file path
            filepath = self.filepath
            with open(filepath, "wb") as file:
                file.write(compressed_data)

            duration = serialized["t"]
            num_keyframes = len(serialized["kfs"])

            # Include information about the rig type in the report
            rig_type = (
                "Deform Bone Rig" if use_deform_bone_serialization else "Motor6D Rig"
            )
            self.report(
                {"INFO"},
                f"Baked {rig_type} animation data exported to {filepath} "
                f"({num_keyframes} keyframes, {duration:.2f} seconds, {desired_fps} FPS).",
            )
            return {"FINISHED"}
        except Exception as e:
            self.report({"ERROR"}, f"Error during baking: {str(e)}")
            return {"CANCELLED"}


def _is_motor6d_bone(bone):
    return "transform" in bone and "transform1" in bone and "nicetransform" in bone


def _find_import_target_armature(context):
    """Target armature from the panel's Target field, else the active armature."""
    settings = getattr(context.scene, "rbx_anim_settings", None)
    name = settings.rbx_anim_armature if settings else None
    ao = get_object_by_name(name, context.scene) if name else None
    if ao is not None and ao.type == "ARMATURE":
        return ao
    active = context.view_layer.objects.active
    if active is not None and active.type == "ARMATURE":
        return active
    armatures = [o for o in context.scene.objects if o.type == "ARMATURE"]
    return armatures[0] if len(armatures) == 1 else None


def _assign_action(ao, action):
    ad = ao.animation_data or ao.animation_data_create()
    ad.action = action
    slots = getattr(action, "slots", None)
    if slots is not None and len(slots) and hasattr(ad, "action_slot"):
        try:
            ad.action_slot = slots[0]
        except Exception:
            pass


class OBJECT_OT_ImportRobloxAnimations(Operator, ImportHelper):
    bl_label = "Import Animations"
    bl_idname = "object.rbxanims_import_animations"
    bl_description = (
        "Import Roblox animations (KeyframeSequences in .rbxm / .rbxmx files) onto the "
        "generated armature. Each animation becomes its own action (R6 and R15)"
    )
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".rbxmx"
    filter_glob: StringProperty(default="*.rbxm;*.rbxmx", options={"HIDDEN"})
    files: bpy.props.CollectionProperty(type=bpy.types.OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})

    import_folder: bpy.props.BoolProperty(
        name="Whole Folder",
        description="Import every .rbxm/.rbxmx in the current folder and all its subfolders",
        default=False,
    )
    skip_unmatched: bpy.props.BoolProperty(
        name="Skip Other Rig Types",
        description="Skip animations where fewer than half the body parts exist on this armature (e.g. R15 animations on an R6 rig)",
        default=True,
    )
    replace_existing: bpy.props.BoolProperty(
        name="Replace Same-Named Actions",
        description="Re-importing an animation replaces the action of the same name instead of adding a .001 copy",
        default=True,
    )

    @classmethod
    def poll(cls, context):
        return context.scene is not None and any(o.type == "ARMATURE" for o in context.scene.objects)

    def draw(self, context):
        layout = self.layout
        ao = _find_import_target_armature(context)
        layout.label(text=f"Target: {ao.name if ao else 'none - set Target in the panel'}", icon="ARMATURE_DATA")
        layout.prop(self, "import_folder")
        layout.prop(self, "skip_unmatched")
        layout.prop(self, "replace_existing")
        layout.label(text="Uses the scene frame rate.", icon="INFO")

    def execute(self, context):
        from ..animation.keyframe_files import collect_animation_files, read_animation_file
        from ..animation.import_export import import_animation_preserve_ik
        from ..server.requests import import_animation_data

        ao = _find_import_target_armature(context)
        if ao is None:
            self.report({"ERROR"}, "Pick the armature in RBXMonkey > Armature Operations > Target first.")
            return {"CANCELLED"}

        paths = [os.path.join(self.directory, f.name) for f in self.files if f.name]
        if not paths and self.filepath:
            paths = [self.filepath]
        folder = self.directory or os.path.dirname(self.filepath)
        files = collect_animation_files(paths, folder, recursive=self.import_folder)
        if not files:
            self.report({"ERROR"}, "No .rbxm / .rbxmx files selected.")
            return {"CANCELLED"}

        bone_names = {b.name for b in ao.data.bones}
        has_motor6d = any(_is_motor6d_bone(b) for b in ao.data.bones)
        deform_rig = (not has_motor6d) and is_deform_bone_rig(ao)

        prev_active = context.view_layer.objects.active
        prev_mode = ao.mode
        context.view_layer.objects.active = ao
        if ao.mode != "POSE":
            bpy.ops.object.mode_set(mode="POSE")

        imported, skipped, failed = [], [], []
        created_names = set()  # never replace an action made earlier in this same run
        partial = set()
        wm = context.window_manager
        wm.progress_begin(0, len(files))
        try:
            for index, path in enumerate(files):
                wm.progress_update(index)
                try:
                    anims = read_animation_file(path)
                except Exception as exc:
                    failed.append(f"{os.path.basename(path)}: {exc}")
                    continue
                for anim in anims:
                    animated = anim["pose_names"] - {"HumanoidRootPart"}
                    matched = animated & bone_names
                    coverage = len(matched) / len(animated) if animated else 0.0
                    if not matched or (self.skip_unmatched and coverage < 0.5):
                        skipped.append(anim["name"])
                        continue
                    partial.update(animated - bone_names)
                    data = anim["data"]
                    data["is_deform_bone_rig"] = deform_rig

                    name = anim["name"]
                    old = bpy.data.actions.get(name)
                    if old is not None and self.replace_existing and name not in created_names:
                        bpy.data.actions.remove(old)

                    result = {}

                    def _do_import(data=data, name=name):
                        result["action"] = import_animation_data(ao, data, name, root_relative=True)

                    try:
                        import_animation_preserve_ik(_do_import)
                    except Exception as exc:
                        traceback.print_exc()
                        failed.append(f"{name}: {exc}")
                        continue
                    action = result.get("action")
                    if action is None:
                        continue
                    action.use_fake_user = True
                    created_names.add(action.name)
                    action["rbx_loop"] = anim["loop"]
                    action["rbx_source_file"] = path
                    imported.append((action, data["t"]))
        finally:
            wm.progress_end()

        if imported:
            # Show the first imported animation, with the timeline fitted to it.
            action, length = imported[0]
            _assign_action(ao, action)
            scene = context.scene
            scene.frame_start = 0
            scene.frame_end = max(1, math.ceil(round(length * get_scene_fps(), 6)))
            scene.frame_set(0)

        try:
            if prev_mode != "POSE":
                bpy.ops.object.mode_set(mode=prev_mode)
            if prev_active is not None:
                context.view_layer.objects.active = prev_active
        except Exception:
            pass

        for line in failed:
            print("RBXMonkey animation import failed:", line)
        msg = f"Imported {len(imported)} animation(s) onto {ao.name}"
        if skipped:
            msg += f"; skipped {len(skipped)} for a different rig type"
        if failed:
            msg += f"; {len(failed)} failed (see system console)"
        if partial:
            msg += f". No bone for: {', '.join(sorted(partial))}"
        if imported:
            msg += ". Switch animations in Dope Sheet > Action Editor."
        self.report({"WARNING"} if (failed or not imported) else {"INFO"}, msg)
        return {"FINISHED"} if imported else {"CANCELLED"}
