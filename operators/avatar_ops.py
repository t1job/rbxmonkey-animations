"""Import a Roblox user's avatar as a rigged character, by username."""

import bpy

from .import_ops import _LAZY_PLACE_IMPORTS, _require_rbxm_login, OBJECT_OT_ImportRbxm


class OBJECT_OT_ImportAvatar(bpy.types.Operator):
    bl_label = "Import Avatar"
    bl_idname = "object.rbxanims_import_avatar"
    bl_description = (
        "Type a Roblox username to import that player's avatar, rigged and ready to animate. "
        "Roblox login is required"
    )
    bl_options = {"UNDO"}

    username: bpy.props.StringProperty(
        name="Username",
        description="Roblox username, user ID or profile link",
        default="",
        maxlen=200,
    )
    rig_type: bpy.props.EnumProperty(
        name="Rig",
        description="Body type to build the avatar on",
        items=[
            ("AVATAR", "Avatar's Own", "Use the body type the player wears"),
            ("R6", "R6", "Six-part classic body. 3D clothing is left out"),
            ("R15", "R15", "Fifteen-part body"),
        ],
        default="AVATAR",
    )
    accessories: bpy.props.BoolProperty(
        name="Accessories",
        description="Include hats, hair, 3D clothing and other accessories",
        default=True,
    )

    # Settings read by the model importer this reuses.
    mesh_lod = "0"
    import_beams = False
    import_decals = True
    material_defaults = "2022"
    terrain_decimate = "0"
    terrain_smooth = True
    terrain_blend = True

    def invoke(self, context, event):
        if not _require_rbxm_login(self):
            return {"CANCELLED"}
        return context.window_manager.invoke_props_dialog(
            self, width=340, title="Import Avatar", confirm_text="Import"
        )

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.activate_init = True
        layout.prop(self, "username")
        layout.activate_init = False
        layout.row().prop(self, "rig_type", expand=True)
        layout.prop(self, "accessories")

    def execute(self, context):
        from ..core import auth
        from ..rig import avatar, filemesh, textures

        # Roblox only serves current heads and faces to signed-in users.
        if not _require_rbxm_login(self):
            return {"CANCELLED"}

        window = context.window
        if window is not None:
            window.cursor_set("WAIT")
        try:
            try:
                meta = avatar.load_avatar(
                    self.username, self.rig_type, self.accessories, auth.get_auth_headers()
                )
            except (avatar.AvatarError, RuntimeError) as exc:
                self.report({"ERROR"}, str(exc))
                return {"CANCELLED"}
            notes = meta.pop("avatar_notes")
            rig_type = meta.pop("avatar_rig_type")
            name = meta["rigName"]
            result = OBJECT_OT_ImportRbxm._import_one(self, context, "", meta_loaded=meta)
        finally:
            if window is not None:
                window.cursor_set("DEFAULT")
            if not _LAZY_PLACE_IMPORTS:
                filemesh.release_import_cache()
                textures.release_import_byte_cache()

        if result != "FINISHED":
            return {"CANCELLED"}
        notes += [part.split(" (")[0] + " (mesh not available)" for part in self.skipped_parts]
        if notes:
            for note in notes:
                print(f"[RbxAvatar] left out: {note}")
            shown = ", ".join(notes[:3]) + (f" and {len(notes) - 3} more" if len(notes) > 3 else "")
            self.report({"WARNING"}, f"Imported {name} ({rig_type}). Left out: {shown}")
        else:
            self.report({"INFO"}, f"Imported {name} ({rig_type})")
        return {"FINISHED"}
