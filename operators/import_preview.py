"""
Preview on Click for the rig importers (Import Rig .obj, Import Roblox).

Clicking a file in the importer's file browser imports it for real, records
every datablock that import created, and frames the 3D View on it.  The next
click, Cancel, or the actual Import removes exactly those datablocks again
(``bpy.data.batch_remove``), so nothing that existed before is touched.

The file browser is a temporary screen where context overrides (and many
operators) are refused, so the work is queued from ``check()`` and done in a
timer under a main-window 3D View override, like the animation preview.
"""

import os
import traceback
from types import SimpleNamespace

import bpy
from mathutils import Vector

from .animation_ops import _main_view3d_override, _redraw_file_browsers

# Datablock collections an import can add to.
_ID_TYPES = (
    "objects", "collections", "meshes", "materials", "images", "textures",
    "node_groups", "armatures", "actions", "curves", "lights", "cameras",
    "lattices", "worlds", "pointclouds", "hair_curves", "volumes", "cache_files",
    "fonts", "particles",
)
# Places stream geometry in the background for a long time; models only.
PLACE_EXTS = (".rbxl", ".rbxlx")
MAX_PREVIEW_BYTES = 64 * 1024 * 1024
MAX_PREVIEW_PARTS = 1000

ui = {"info": ""}
_state = {"active": False}
_pending = {"job": None}
_flag = {"previewing": False}


def is_previewing():
    """True while a preview import runs (importers skip their pop-up dialogs)."""
    return _flag["previewing"]


# ---------------------------------------------------------------------------
def _snapshot():
    return {
        name: {idb.as_pointer() for idb in getattr(bpy.data, name)}
        for name in _ID_TYPES
        if hasattr(bpy.data, name)
    }


def _created_since(snap):
    out = []
    for name, ptrs in snap.items():
        for idb in getattr(bpy.data, name):
            p = idb.as_pointer()
            if p not in ptrs:
                out.append((name, idb.name, p))
    return out


def _rollback():
    ids = []
    for coll_name, name, ptr in _state.get("created") or ():
        idb = getattr(bpy.data, coll_name).get(name)
        if idb is not None and idb.as_pointer() == ptr:
            ids.append(idb)
    _state["created"] = []
    if ids:
        try:
            bpy.data.batch_remove(ids)
        except Exception:
            traceback.print_exc()
    settings = _scene_settings()
    target = _state.get("rig_target")
    if settings is not None and target is not None:
        try:
            settings.rbx_anim_armature = target
        except (TypeError, ValueError):
            pass


def _scene_settings():
    scene = bpy.data.scenes.get(_state.get("scene", ""))
    return getattr(scene, "rbx_anim_settings", None) if scene else None


def _rv3d():
    override = _main_view3d_override(bpy.context)
    area = override.get("area")
    if area is None:
        return None
    return area.spaces.active.region_3d


def _frame(objs):
    rv3d = _rv3d()
    if rv3d is None:
        return
    pts = []
    for obj in objs:
        if obj.type not in {"MESH", "ARMATURE", "CURVE"}:
            continue
        mw = obj.matrix_world
        pts.extend(mw @ Vector(c) for c in obj.bound_box)
    if not pts:
        return
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    rv3d.view_location = (lo + hi) / 2.0
    rv3d.view_distance = max((hi - lo).length * 1.2, 2.0)


# ---------------------------------------------------------------------------
def _begin(context):
    if _state.get("active"):
        return
    scene = context.scene
    settings = getattr(scene, "rbx_anim_settings", None)
    view_layer = context.view_layer
    active = view_layer.objects.active
    rv3d = _rv3d()
    _state.clear()
    _state.update(
        active=True,
        scene=scene.name,
        rig_target=settings.rbx_anim_armature if settings else None,
        active_obj=active.name if active else None,
        active_mode=active.mode if active else "OBJECT",
        selected=[o.name for o in context.selected_objects],
        view=(
            rv3d.view_location.copy(), rv3d.view_distance,
            rv3d.view_rotation.copy(), rv3d.view_perspective,
        ) if rv3d else None,
        created=[],
        key=None,
        kind=None,
    )
    if active is not None and active.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")


def end(context=None, restore_view=True):
    """Remove the preview and put the scene back as it was."""
    _pending["job"] = None
    if not _state.get("active"):
        ui["info"] = ""
        return
    _rollback()
    scene = bpy.data.scenes.get(_state.get("scene", ""))
    if scene is not None:
        view_layer = bpy.context.view_layer
        for obj in list(bpy.context.selected_objects):
            obj.select_set(False)
        for name in _state.get("selected") or ():
            obj = scene.objects.get(name)
            if obj is not None:
                obj.select_set(True)
        active = scene.objects.get(_state.get("active_obj") or "")
        if active is not None:
            view_layer.objects.active = active
            mode = _state.get("active_mode") or "OBJECT"
            if mode != "OBJECT":
                try:
                    with bpy.context.temp_override(**_main_view3d_override(bpy.context)):
                        bpy.ops.object.mode_set(mode=mode)
                except Exception:
                    pass  # called from the file browser screen; harmless
    view = _state.get("view")
    rv3d = _rv3d()
    if restore_view and view and rv3d is not None:
        rv3d.view_location, rv3d.view_distance, rv3d.view_rotation, rv3d.view_perspective = view
    if _state.get("kind") == "RBXM":
        try:
            from ..rig import filemesh, textures
            from .import_ops import _LAZY_PLACE_IMPORTS

            if not _LAZY_PLACE_IMPORTS:
                filemesh.release_import_cache()
                textures.release_import_byte_cache()
        except Exception:
            pass
    _state.clear()
    _state["active"] = False
    ui["info"] = ""


def _show_blocks(context, name, meta):
    """Preview a place / big model as one mesh of coloured part boxes.

    Every part becomes a box at its CFrame and Size (MeshParts and wedges
    too), with one material per colour so Solid view shows them.  Nothing is
    downloaded, so even large places appear in about a second."""
    import numpy as np

    entries = []
    for e in meta.get("partAux") or ():
        cf, size = e.get("part_cf"), e.get("part_size")
        if not cf or len(cf) < 12 or not size or len(size) < 3:
            continue
        if float(e.get("transparency") or 0.0) >= 0.999:
            continue
        if not all(map(np.isfinite, cf[:3])) or max(abs(v) for v in cf[:3]) > 1e5:
            continue  # parts parked far away (hidden storage) would wreck framing
        entries.append(e)
    if not entries:
        ui["info"] = f"{name}: no visible parts to preview"
        return

    n = len(entries)
    cfs = np.array([e["part_cf"][:12] for e in entries], dtype=np.float64)
    sizes = np.array([e["part_size"][:3] for e in entries], dtype=np.float64)
    corners = np.array(
        [[x, y, z] for x in (-0.5, 0.5) for y in (-0.5, 0.5) for z in (-0.5, 0.5)]
    )
    rot = cfs[:, 3:12].reshape(n, 3, 3)
    local = corners[None, :, :] * sizes[:, None, :]           # (n, 8, 3)
    world = np.einsum("nij,nkj->nki", rot, local) + cfs[:, None, 0:3]
    # Roblox (x, y, z) -> Blender (x, -z, y)
    verts = np.stack((world[..., 0], -world[..., 2], world[..., 1]), axis=-1).reshape(-1, 3)
    quads = np.array(
        [[0, 1, 3, 2], [4, 6, 7, 5], [0, 4, 5, 1], [2, 3, 7, 6], [0, 2, 6, 4], [1, 5, 7, 3]]
    )
    faces = (quads[None, :, :] + (np.arange(n) * 8)[:, None, None]).reshape(-1, 4)

    snap = _snapshot()
    try:
        mesh = bpy.data.meshes.new("RBX_PreviewBlocks")
        mesh.vertices.add(len(verts))
        mesh.vertices.foreach_set("co", verts.astype(np.float32).ravel())
        mesh.loops.add(faces.size)
        mesh.loops.foreach_set("vertex_index", faces.astype(np.int32).ravel())
        mesh.polygons.add(len(faces))
        mesh.polygons.foreach_set("loop_start", np.arange(0, faces.size, 4, dtype=np.int32))
        mesh.polygons.foreach_set("loop_total", np.full(len(faces), 4, dtype=np.int32))

        # One material per (rounded) colour.
        palette, index = {}, np.empty(n, dtype=np.int32)
        for i, e in enumerate(entries):
            col = e.get("color") or (0.64, 0.64, 0.64)
            key = tuple(round(float(c) * 15) / 15 for c in col[:3])
            if key not in palette:
                if len(palette) >= 200:
                    key = min(palette, key=lambda k: sum((a - b) ** 2 for a, b in zip(k, key)))
                else:
                    mat = bpy.data.materials.new(f"RBX_Preview_{len(palette)}")
                    mat.diffuse_color = (*key, 1.0)
                    mesh.materials.append(mat)
                    palette[key] = len(palette)
            index[i] = palette[key]
        mesh.polygons.foreach_set("material_index", np.repeat(index, 6))
        mesh.update(calc_edges=True)
        mesh.validate()
        obj = bpy.data.objects.new(f"Preview: {name}", mesh)
        context.scene.collection.objects.link(obj)
    finally:
        _state["created"] = _created_since(snap)
    context.view_layer.update()
    # Frame where most of the parts are: places often have a few far-off
    # parts (lobbies, storage) that would shrink the map to a dot.
    centres = np.stack((cfs[:, 0], -cfs[:, 2], cfs[:, 1]), axis=-1)
    lo, hi = np.percentile(centres, 5, axis=0), np.percentile(centres, 95, axis=0)
    rv3d = _rv3d()
    if rv3d is not None:
        rv3d.view_location = Vector(((lo + hi) / 2.0).tolist())
        rv3d.view_distance = max(float(np.linalg.norm(hi - lo)) * 1.1, 10.0)
    ui["info"] = f"{name}: {n} parts (quick block preview; Import loads the real meshes)"


def _show(context, kind, path, options):
    from . import import_ops

    if not path or not os.path.isfile(path):
        return
    key = (kind, path, tuple(sorted(options.items())))
    if _state.get("key") == key:
        return
    ext = os.path.splitext(path)[1].lower()
    name = os.path.basename(path)
    _begin(context)
    _rollback()
    _state["key"] = key
    _state["kind"] = kind
    if os.path.getsize(path) > MAX_PREVIEW_BYTES:
        ui["info"] = f"{name}: too large to preview (press Import)"
        return
    if kind == "RBXM":
        try:
            from ..core.rbxm import parse_rbxm

            with open(path, "rb") as handle:
                meta = parse_rbxm(handle.read())
        except Exception as exc:
            ui["info"] = f"{name}: can't read this file ({exc})"
            return
        n_parts = len(meta.get("partAux") or [])
        # Places stream in for a long time and big models download many
        # meshes, so they get a quick block preview (no downloads) instead.
        if ext in PLACE_EXTS or n_parts > MAX_PREVIEW_PARTS:
            _show_blocks(context, name, meta)
            return

    messages = []

    def report(level, msg):
        messages.append((next(iter(level), "INFO"), msg))

    snap = _snapshot()
    _flag["previewing"] = True
    try:
        if kind == "OBJ":
            proxy = SimpleNamespace(properties=SimpleNamespace(filepath=path), report=report)
            res = import_ops.OBJECT_OT_ImportModel._execute_import(proxy, context)
            ok = "FINISHED" in res
        else:
            proxy = SimpleNamespace(report=report, **options)
            ok = import_ops.OBJECT_OT_ImportRbxm._import_one(proxy, context, path) == "FINISHED"
    except Exception as exc:
        traceback.print_exc()
        ok = False
        messages.append(("ERROR", str(exc)))
    finally:
        _flag["previewing"] = False
        import_ops._pending_weapon_import.clear()
        _state["created"] = _created_since(snap)

    objs = [
        bpy.data.objects.get(n) for c, n, _p in _state["created"] if c == "objects"
    ]
    objs = [o for o in objs if o is not None]
    if not ok or not objs:
        err = next((m for lvl, m in messages if lvl == "ERROR"), None)
        ui["info"] = f"{name}: {err or 'nothing to preview'}"
        _rollback()
        return
    context.view_layer.update()
    _frame(objs)
    parts = sum(1 for o in objs if o.type == "MESH")
    rig = any(o.type == "ARMATURE" for o in objs)
    ui["info"] = f"{name}: {parts} parts" + (", with armature" if rig else "")


def _tick():
    job = _pending["job"]
    _pending["job"] = None
    if job is None:
        return None
    override = _main_view3d_override(bpy.context)
    if not override:
        ui["info"] = "Preview needs a 3D Viewport open in the main window"
        _redraw_file_browsers()
        return None
    try:
        with bpy.context.temp_override(**override):
            if job[0] == "END":
                end(bpy.context)
            else:
                _show(bpy.context, *job)
    except Exception as exc:
        traceback.print_exc()
        ui["info"] = f"Preview failed: {exc}"
    _redraw_file_browsers()
    return None


def queue(kind, path, options=None):
    """From an importer's check(): preview ``path`` once the browser is idle."""
    if not path or os.path.isdir(path) or not os.path.splitext(path)[1]:
        return
    first = _pending["job"] is None
    _pending["job"] = (kind, path, dict(options or {}))
    if (_state.get("key") or (None, None))[:2] != (kind, path):
        ui["info"] = f"Loading preview of {os.path.basename(path)}..."
    if first:
        bpy.app.timers.register(_tick, first_interval=0.05)


def queue_end():
    first = _pending["job"] is None
    _pending["job"] = ("END",)
    if first:
        bpy.app.timers.register(_tick, first_interval=0.0)


def draw_box(layout, enabled):
    box = layout.box()
    box.label(text="Preview", icon="HIDE_OFF")
    if not enabled:
        box.label(text="Off")
    elif ui["info"]:
        for line in _wrap(ui["info"], 34):
            box.label(text=line)
    else:
        box.label(text="Click a file to preview it")


def _wrap(text, width):
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines or [""]
