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


# ----------------------------------------------------------------------------
# Click-to-preview while the Import Animations file browser is open
# ----------------------------------------------------------------------------
_PREVIEW_ACTION = "__RBX_AnimPreview"
_preview = {}  # state saved when a preview starts; restored on cancel/import
_preview_ui = {"info": ""}  # text shown in the file browser sidebar
_pending = {"path": None}  # file clicked, waiting for the timer to preview it

# The file browser is a temporary screen, and Blender refuses viewport operators
# (playback, mode switches) from it. So check() only queues the clicked file and a
# timer does the work in the main window, where those operators are allowed.


def _main_view3d_override(context):
    """Context override for a 3D View in a normal (non-temporary) window."""
    for win in context.window_manager.windows:
        screen = win.screen
        if getattr(screen, "is_temporary", False):
            continue
        for area in screen.areas:
            if area.type == "VIEW_3D":
                region = next((r for r in area.regions if r.type == "WINDOW"), None)
                return {"window": win, "screen": screen, "area": area, "region": region}
    return {}


def _is_playing(context):
    return any(w.screen.is_animation_playing for w in context.window_manager.windows)


def _redraw_file_browsers():
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == "FILE_BROWSER":
                area.tag_redraw()


def _run_in_main_window(fn):
    """Run ``fn()`` with a main-window 3D View context: now if allowed, else from a timer."""
    override = bpy.context.temp_override(**_main_view3d_override(bpy.context))
    try:
        override.__enter__()
        entered = True
    except Exception:
        entered = False  # called from the file browser's temporary screen
    if entered:
        try:
            fn()
        except Exception:
            traceback.print_exc()
        finally:
            override.__exit__(None, None, None)
        return

    def later():
        try:
            with bpy.context.temp_override(**_main_view3d_override(bpy.context)):
                fn()
        except Exception:
            traceback.print_exc()
        return None

    bpy.app.timers.register(later, first_interval=0.0)


def _preview_begin(context, ao):
    """Remember everything the preview will touch so it can be put back exactly."""
    if _preview.get("rig") == ao.name:
        return
    _preview_end(context)
    scene = context.scene
    ad = ao.animation_data
    action = ad.action if ad else None
    slot = getattr(ad, "action_slot", None) if ad else None
    _preview.update(
        rig=ao.name,
        scene=scene.name,
        action=action.name if action else None,
        slot=getattr(slot, "identifier", None) if slot else None,
        frames=(scene.frame_start, scene.frame_end, scene.frame_current),
        pose={pb.name: (pb.rotation_mode, pb.matrix_basis.copy()) for pb in ao.pose.bones},
        mode=ao.mode,
        active=context.view_layer.objects.active.name if context.view_layer.objects.active else None,
        played=False,
        path=None,
    )


def _preview_cancel_pending():
    _pending["path"] = None
    if bpy.app.timers.is_registered(_preview_tick):
        bpy.app.timers.unregister(_preview_tick)


def _preview_end(context):
    """Stop the preview and restore the rig, timeline and playback state."""
    _preview_cancel_pending()
    _preview_ui["info"] = ""
    if not _preview:
        return
    state = dict(_preview)
    _preview.clear()
    ao = bpy.data.objects.get(state.get("rig") or "")
    scene = bpy.data.scenes.get(state.get("scene") or "")
    frames = state.get("frames")

    if ao is not None and ao.type == "ARMATURE":
        ad = ao.animation_data
        original = bpy.data.actions.get(state["action"]) if state.get("action") else None
        if ad is not None:
            ad.action = original
            if original is not None and hasattr(ad, "action_slot") and state.get("slot"):
                for slot in getattr(original, "slots", []):
                    if slot.identifier == state["slot"]:
                        try:
                            ad.action_slot = slot
                        except Exception:
                            pass
                        break
        for name, (rot_mode, basis) in state.get("pose", {}).items():
            pb = ao.pose.bones.get(name)
            if pb is not None:
                pb.rotation_mode = rot_mode
                pb.matrix_basis = basis
    preview_action = bpy.data.actions.get(_PREVIEW_ACTION)
    if preview_action is not None:
        bpy.data.actions.remove(preview_action)
    if scene is not None and frames:
        scene.frame_start, scene.frame_end = frames[0], frames[1]
        scene.frame_set(frames[2])

    def restore_viewport_state():
        if state.get("played") and _is_playing(bpy.context):
            bpy.ops.screen.animation_cancel(restore_frame=False)
            if scene is not None and frames:
                scene.frame_set(frames[2])
        rig = bpy.data.objects.get(state.get("rig") or "")
        if rig is not None and state.get("mode") and rig.mode != state["mode"]:
            bpy.context.view_layer.objects.active = rig
            bpy.ops.object.mode_set(mode=state["mode"])
        active = bpy.data.objects.get(state.get("active") or "")
        if active is not None:
            bpy.context.view_layer.objects.active = active

    _run_in_main_window(restore_viewport_state)


def _preview_show(context, ao, path):
    """Pose the rig with the first fitting animation in ``path`` and play it.

    Must run with a main-window context (see _preview_tick)."""
    from ..animation.keyframe_files import read_animation_file
    from ..animation.import_export import import_animation_preserve_ik
    from ..server.requests import import_animation_data

    if path == _preview.get("path"):
        return
    _preview["path"] = path
    try:
        anims = read_animation_file(path)
    except Exception as exc:
        _preview_ui["info"] = f"Can't read file: {exc}"
        return
    bone_names = {b.name for b in ao.data.bones}

    def coverage(anim):
        parts = anim["pose_names"] - {"HumanoidRootPart"}
        return (len(parts & bone_names) / len(parts)) if parts else 0.0

    # Same rule as the import: at least half the animation's body parts must exist on
    # the rig (an R15 animation shares only "Head" with an R6 rig).
    pick = max(anims, key=coverage) if anims else None
    if pick is None or coverage(pick) < 0.5:
        _preview_end(context)  # don't leave the previous clip playing
        if not anims:
            _preview_ui["info"] = "No animations in this file"
        else:
            _preview_ui["info"] = "Not for this rig: body parts don't match (R15 animation on an R6 rig, or the other way round?)"
        return

    data = pick["data"]
    has_motor6d = any(_is_motor6d_bone(b) for b in ao.data.bones)
    data["is_deform_bone_rig"] = (not has_motor6d) and is_deform_bone_rig(ao)

    old = bpy.data.actions.get(_PREVIEW_ACTION)
    if old is not None:
        bpy.data.actions.remove(old)

    scene = context.scene
    scene.frame_start = 0
    scene.frame_end = max(1, math.ceil(round(data["t"] * get_scene_fps(), 6)))
    context.view_layer.objects.active = ao
    import_animation_preserve_ik(
        lambda: import_animation_data(
            ao, data, _PREVIEW_ACTION, root_relative=True, clear_animation_data=False
        )
    )
    scene.frame_set(0)
    if not _is_playing(context):
        bpy.ops.screen.animation_play()
        _preview["played"] = True
    extra = f" (+{len(anims) - 1} more in file)" if len(anims) > 1 else ""
    _preview_ui["info"] = f"{pick['name']}: {data['t']:.2f}s, {len(data['kfs'])} keyframes{extra}"


def _preview_tick():
    """Timer: preview the queued file in the main window."""
    path = _pending.get("path")
    _pending["path"] = None
    if not path:
        return None
    override = _main_view3d_override(bpy.context)
    if not override:
        _preview_ui["info"] = "Preview needs a 3D Viewport open in the main window"
    else:
        try:
            with bpy.context.temp_override(**override):
                ctx = bpy.context
                ao = _find_import_target_armature(ctx)
                if ao is not None:
                    _preview_begin(ctx, ao)
                    _preview_show(ctx, ao, path)
        except Exception as exc:
            traceback.print_exc()
            _preview_ui["info"] = f"Preview failed: {exc}"
    _redraw_file_browsers()
    return None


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
    preview: bpy.props.BoolProperty(
        name="Preview on Click",
        description="Clicking a file plays its animation on the rig while this window is open. "
        "Cancelling or importing puts the rig, timeline and playback back as they were",
        default=True,
    )

    def invoke(self, context, event):
        _preview_end(context)  # leftover from a dialog that closed unexpectedly
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def check(self, context):
        """Called by the file browser whenever the selected file changes."""
        if not self.preview:
            if _preview:
                _preview_end(context)
                return True
            return False
        from ..animation.keyframe_files import ANIMATION_EXTENSIONS

        path = self.filepath
        if not path.lower().endswith(ANIMATION_EXTENSIONS) or not os.path.isfile(path):
            return False
        if path == _preview.get("path") or path == _pending.get("path"):
            return False
        _pending["path"] = path
        _preview_ui["info"] = "Loading preview..."
        if not bpy.app.timers.is_registered(_preview_tick):
            bpy.app.timers.register(_preview_tick, first_interval=0.0)
        return True

    def cancel(self, context):
        _preview_end(context)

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
        layout.separator()
        layout.prop(self, "preview")
        if self.preview:
            info = _preview_ui.get("info") or "Click a file to preview it on the rig."
            box = layout.box()
            for i, line in enumerate(info.split(": ", 1) if ": " in info else [info]):
                box.label(text=line, icon="PLAY" if i == 0 else "BLANK1")
        layout.label(text="Keeps the scene frame rate and frame range.", icon="INFO")

    def execute(self, context):
        from ..animation.keyframe_files import collect_animation_files, read_animation_file
        from ..animation.import_export import import_animation_preserve_ik
        from ..server.requests import import_animation_data

        _preview_end(context)  # put the rig back before the real import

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

        # The importer sets the timeline to each animation's length (IK baking
        # samples that range). Restore the user's timeline afterwards.
        scene = context.scene
        user_frames = (scene.frame_start, scene.frame_end, scene.frame_current)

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
                        result["action"] = import_animation_data(
                            ao, data, name, root_relative=True, clear_animation_data=False
                        )

                    try:
                        scene.frame_start = 0
                        scene.frame_end = max(1, math.ceil(round(data["t"] * get_scene_fps(), 6)))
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
            scene.frame_start, scene.frame_end = user_frames[0], user_frames[1]

        if imported:
            # Show the first imported animation; the timeline stays as the user set it.
            _assign_action(ao, imported[0][0])
        scene.frame_set(user_frames[2])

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
