"""Build a Roblox character from a username, the way Studio does.

Studio's ``Players:CreateHumanoidModelFromUserId`` only exists inside the
engine, so this module repeats its steps from public web data:

  1. username -> user id -> avatar (worn assets, body colours, scales)
  2. download each worn asset (body parts, head, accessories, clothing)
  3. swap body parts onto the default R6/R15 character, apply the avatar
     scales, and join everything through matching attachments
  4. hand the finished instance tree to the normal ``.rbxm`` parser

R15 uses the "artist intent" joint positions and the MeshPart versions of
heads and accessories, which is what current Studio builds use.

bpy-free apart from the online-access check inside ``filemesh``.
"""

from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from ..core.rbxm import (
    RbxmError,
    _cf,
    _cf_multiply,
    _content_to_str,
    _find_descendant_of_class,
    _first_prop,
    _Instance,
    _parse_chunks,
    parse_instances,
)
from .avatar_scale import compute_limb_scale
from .filemesh import _fetch_url_bytes, _require_online_access

_USERNAMES_URL = "https://users.roblox.com/v1/usernames/users"
_USER_URL = "https://users.roblox.com/v1/users/{}"
_AVATAR_URL = "https://avatar.roblox.com/v2/avatar/users/{}/avatar"
_ASSET_URL = "https://assetdelivery.roblox.com/v1/asset/?id={}"
_ASSET_URL_AUTH = "https://apis.roblox.com/asset-delivery-api/v1/assetId/{}"

_DEFAULT_SHIRT = "rbxassetid://855777285"
_DEFAULT_PANTS = "rbxassetid://867826313"
_MAX_JSON_BYTES = 2 * 1024 * 1024
_DOWNLOAD_WORKERS = 8

_IDENTITY = (0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)

Vec3 = Tuple[float, float, float]


class AvatarError(ValueError):
    """A problem worth showing to the user as-is."""


# ---------------------------------------------------------------------------
# Default characters (sizes, attachment positions and joints of the stock rigs)
# ---------------------------------------------------------------------------

# name: (mesh id, size, {attachment: position})
_R15_PARTS: Dict[str, Tuple[int, Vec3, Dict[str, Vec3]]] = {
    "LowerTorso": (7430071109, (2.0, 0.4001, 1.0), {
        "RootRigAttachment": (0.0, -0.2, 0.0), "WaistRigAttachment": (0.0, 0.2, 0.0),
        "LeftHipRigAttachment": (-0.5, -0.2, 0.0), "RightHipRigAttachment": (0.5, -0.2, 0.0),
        "WaistCenterAttachment": (0.0, -0.2, 0.0), "WaistFrontAttachment": (0.0, -0.2, -0.5),
        "WaistBackAttachment": (0.0, -0.2, 0.5)}),
    "UpperTorso": (7430071038, (2.0, 1.6, 1.0), {
        "WaistRigAttachment": (0.0, -0.8, 0.0), "NeckRigAttachment": (0.0, 0.8, 0.0),
        "LeftShoulderRigAttachment": (-1.0, 0.563, 0.0), "RightShoulderRigAttachment": (1.0, 0.563, 0.0),
        "BodyFrontAttachment": (0.0, -0.2, -0.5), "BodyBackAttachment": (0.0, -0.2, 0.5),
        "LeftCollarAttachment": (-1.0, 0.8, 0.0), "RightCollarAttachment": (1.0, 0.8, 0.0),
        "NeckAttachment": (0.0, 0.8, 0.0)}),
    "Head": (123480233606534, (1.1962, 1.2029, 1.1979), {
        "FaceFrontAttachment": (0.0, 0.0, -0.6), "HatAttachment": (0.0, 0.6, 0.0),
        "HairAttachment": (0.0, 0.6, 0.0), "FaceCenterAttachment": (0.0, -0.094, 0.0),
        "NeckRigAttachment": (0.0, -0.586, 0.0)}),
    "LeftUpperArm": (7430071044, (1.0, 1.1687, 1.0), {
        "LeftShoulderRigAttachment": (0.5, 0.3943, 0.0), "LeftElbowRigAttachment": (0.0005, -0.3341, 0.0),
        "LeftShoulderAttachment": (0.0, 0.5843, 0.0)}),
    "LeftLowerArm": (7430071005, (1.0, 1.0519, 1.0), {
        "LeftElbowRigAttachment": (0.0005, 0.2587, 0.0), "LeftWristRigAttachment": (0.0005, -0.5009, 0.0)}),
    "LeftHand": (7430070991, (1.0, 0.3, 1.0), {
        "LeftWristRigAttachment": (0.0005, 0.125, 0.0), "LeftGripAttachment": (0.0, -0.15, 0.0)}),
    "RightUpperArm": (7430071041, (1.0, 1.1687, 1.0), {
        "RightShoulderRigAttachment": (-0.5, 0.3943, 0.0), "RightElbowRigAttachment": (0.0, -0.3342, 0.0),
        "RightShoulderAttachment": (0.0, 0.5843, 0.0)}),
    "RightLowerArm": (7430071013, (1.0, 1.0519, 1.0), {
        "RightElbowRigAttachment": (0.0, 0.2586, 0.0), "RightWristRigAttachment": (0.0, -0.5009, 0.0)}),
    "RightHand": (7430070997, (1.0, 0.3, 1.0), {
        "RightWristRigAttachment": (0.0, 0.125, 0.0), "RightGripAttachment": (0.0, -0.15, 0.0)}),
    "LeftUpperLeg": (7430071065, (1.0, 1.2166, 1.0), {
        "LeftHipRigAttachment": (0.0, 0.4208, 0.0), "LeftKneeRigAttachment": (0.0, -0.4011, 0.0)}),
    "LeftLowerLeg": (7430071049, (1.0, 1.1931, 1.0), {
        "LeftKneeRigAttachment": (0.0, 0.379, 0.0), "LeftAnkleRigAttachment": (0.0, -0.5472, 0.0)}),
    "LeftFoot": (7430071039, (1.0, 0.3, 1.0), {
        "LeftAnkleRigAttachment": (0.0, 0.1019, 0.0), "LeftFootAttachment": (0.0, -0.15, 0.0)}),
    "RightUpperLeg": (7430071119, (1.0, 1.2166, 1.0), {
        "RightHipRigAttachment": (0.0, 0.4208, 0.0), "RightKneeRigAttachment": (0.0, -0.4009, 0.0)}),
    "RightLowerLeg": (7430071105, (1.0, 1.1931, 1.0), {
        "RightKneeRigAttachment": (0.0, 0.3792, 0.0), "RightAnkleRigAttachment": (0.0, -0.5472, 0.0)}),
    "RightFoot": (7430071082, (1.0, 0.3, 1.0), {
        "RightAnkleRigAttachment": (0.0, 0.1019, 0.0), "RightFootAttachment": (0.0, -0.15, 0.0)}),
}
_R15_HEAD_TEXTURE = 111092388570647

# joint name, parent part, child part (both hold a "<joint>RigAttachment")
_R15_JOINTS = (
    ("Root", "HumanoidRootPart", "LowerTorso"),
    ("Waist", "LowerTorso", "UpperTorso"),
    ("Neck", "UpperTorso", "Head"),
    ("LeftShoulder", "UpperTorso", "LeftUpperArm"),
    ("LeftElbow", "LeftUpperArm", "LeftLowerArm"),
    ("LeftWrist", "LeftLowerArm", "LeftHand"),
    ("RightShoulder", "UpperTorso", "RightUpperArm"),
    ("RightElbow", "RightUpperArm", "RightLowerArm"),
    ("RightWrist", "RightLowerArm", "RightHand"),
    ("LeftHip", "LowerTorso", "LeftUpperLeg"),
    ("LeftKnee", "LeftUpperLeg", "LeftLowerLeg"),
    ("LeftAnkle", "LeftLowerLeg", "LeftFoot"),
    ("RightHip", "LowerTorso", "RightUpperLeg"),
    ("RightKnee", "RightUpperLeg", "RightLowerLeg"),
    ("RightAnkle", "RightLowerLeg", "RightFoot"),
)

_R6_PARTS: Dict[str, Tuple[Vec3, Dict[str, Vec3]]] = {
    "Torso": ((2.0, 2.0, 1.0), {
        "NeckAttachment": (0.0, 1.0, 0.0), "BodyFrontAttachment": (0.0, 0.0, -0.5),
        "BodyBackAttachment": (0.0, 0.0, 0.5), "LeftCollarAttachment": (-1.0, 1.0, 0.0),
        "RightCollarAttachment": (1.0, 1.0, 0.0), "WaistFrontAttachment": (0.0, -1.0, -0.5),
        "WaistCenterAttachment": (0.0, -1.0, 0.0), "WaistBackAttachment": (0.0, -1.0, 0.5)}),
    "Head": ((2.0, 1.0, 1.0), {
        "HairAttachment": (0.0, 0.6, 0.0), "HatAttachment": (0.0, 0.6, 0.0),
        "FaceFrontAttachment": (0.0, 0.0, -0.6), "FaceCenterAttachment": (0.0, 0.0, 0.0)}),
    "Left Arm": ((1.0, 2.0, 1.0), {
        "LeftShoulderAttachment": (0.0, 1.0, 0.0), "LeftGripAttachment": (0.0, -1.0, 0.0)}),
    "Right Arm": ((1.0, 2.0, 1.0), {
        "RightShoulderAttachment": (0.0, 1.0, 0.0), "RightGripAttachment": (0.0, -1.0, 0.0)}),
    "Left Leg": ((1.0, 2.0, 1.0), {"LeftFootAttachment": (0.0, -1.0, 0.0)}),
    "Right Leg": ((1.0, 2.0, 1.0), {"RightFootAttachment": (0.0, -1.0, 0.0)}),
}

_R6_CENTER = (-1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0, 0.0)
_R6_RIGHT = (0.0, 0.0, 1.0, 0.0, 1.0, 0.0, -1.0, 0.0, 0.0)
_R6_LEFT = (0.0, 0.0, -1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 0.0)
_R6_JOINTS = (
    ("RootJoint", "HumanoidRootPart", "Torso", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), _R6_CENTER),
    ("Neck", "Torso", "Head", (0.0, 1.0, 0.0), (0.0, -0.5, 0.0), _R6_CENTER),
    ("Left Shoulder", "Torso", "Left Arm", (-1.0, 0.5, 0.0), (0.5, 0.5, 0.0), _R6_LEFT),
    ("Right Shoulder", "Torso", "Right Arm", (1.0, 0.5, 0.0), (-0.5, 0.5, 0.0), _R6_RIGHT),
    ("Left Hip", "Torso", "Left Leg", (-1.0, -1.0, 0.0), (-0.5, 1.0, 0.0), _R6_LEFT),
    ("Right Hip", "Torso", "Right Leg", (1.0, -1.0, 0.0), (0.5, 1.0, 0.0), _R6_RIGHT),
)

_LIMB_COLOR_KEYS = {
    "Head": "head", "Torso": "torso", "UpperTorso": "torso", "LowerTorso": "torso",
    "Left Arm": "left_arm", "LeftUpperArm": "left_arm", "LeftLowerArm": "left_arm", "LeftHand": "left_arm",
    "Right Arm": "right_arm", "RightUpperArm": "right_arm", "RightLowerArm": "right_arm", "RightHand": "right_arm",
    "Left Leg": "left_leg", "LeftUpperLeg": "left_leg", "LeftLowerLeg": "left_leg", "LeftFoot": "left_leg",
    "Right Leg": "right_leg", "RightUpperLeg": "right_leg", "RightLowerLeg": "right_leg", "RightFoot": "right_leg",
}

_BODY_TYPES = {"Torso", "LeftArm", "RightArm", "LeftLeg", "RightLeg"}
_HEAD_TYPES = {"Head", "DynamicHead"}
_FACE_NORMAL_ID = 5  # Enum.NormalId.Front

# What to keep from downloaded assets (drops scripts, cameras, old joints...).
_KEEP_CLASSES = frozenset({
    "Part", "MeshPart", "SpecialMesh", "Attachment", "Bone", "SurfaceAppearance",
    "WrapLayer", "WrapTarget", "Decal", "Texture",
})


# ---------------------------------------------------------------------------
# Web lookups
# ---------------------------------------------------------------------------

def _get_json(url: str, payload: Optional[dict] = None) -> dict:
    headers = {"User-Agent": "RobloxStudio/WinInet", "Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=15.0) as response:
            return json.loads(response.read(_MAX_JSON_BYTES).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise AvatarError("Roblox is limiting requests. Wait a minute and try again.") from exc
        if exc.code in (400, 404):
            raise AvatarError("Roblox has no user with that name or ID.") from exc
        raise AvatarError(f"Roblox returned an error ({exc.code}). Try again later.") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AvatarError("Could not reach Roblox. Check your internet connection.") from exc
    except ValueError as exc:
        raise AvatarError("Roblox sent an unexpected answer. Try again later.") from exc


def lookup_user(text: str) -> Tuple[int, str]:
    """Resolve a username, user ID or profile link to ``(user_id, name)``."""
    query = (text or "").strip().lstrip("@").strip()
    link = re.search(r"/users/(\d+)", query)
    if link:
        query = link.group(1)
    if not query:
        raise AvatarError("Type a Roblox username.")
    if query.isdigit():
        user = _get_json(_USER_URL.format(int(query)))
        return int(user["id"]), str(user["name"])
    found = _get_json(
        _USERNAMES_URL, {"usernames": [query], "excludeBannedUsers": False}
    ).get("data") or []
    if not found:
        raise AvatarError(f"No Roblox user is named '{query}'.")
    return int(found[0]["id"]), str(found[0]["name"])


def _download_asset(asset_id: int, asset_format: str, auth_headers: dict) -> bytes:
    fmt = {"Roblox-AssetFormat": asset_format} if asset_format else {}
    try:
        return _fetch_url_bytes(
            _ASSET_URL.format(asset_id), extra_headers=fmt, trim_mesh_header=False
        )
    except Exception:
        # Some items need a signed-in user.
        if not (auth_headers or {}).get("Authorization"):
            raise
        return _fetch_url_bytes(
            _ASSET_URL_AUTH.format(asset_id),
            extra_headers={**auth_headers, **fmt},
            trim_mesh_header=False,
        )


# ---------------------------------------------------------------------------
# Instance helpers
# ---------------------------------------------------------------------------

def _inverse(cf):
    x, y, z = cf[:3]
    r = cf[3:]
    t = (r[0], r[3], r[6], r[1], r[4], r[7], r[2], r[5], r[8])
    return [
        -(t[0] * x + t[1] * y + t[2] * z),
        -(t[3] * x + t[4] * y + t[5] * z),
        -(t[6] * x + t[7] * y + t[8] * z),
        *t,
    ]


def _at(position, rotation=_IDENTITY[3:]):
    return tuple(float(v) for v in position) + tuple(rotation)


def _orientation(x_deg: float, y_deg: float, z_deg: float):
    """CFrame.fromOrientation: rotations applied in Z, X, Y order."""
    def turn(axis, degrees):
        c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
        if axis == "x":
            return _at((0, 0, 0), (1.0, 0.0, 0.0, 0.0, c, -s, 0.0, s, c))
        if axis == "y":
            return _at((0, 0, 0), (c, 0.0, s, 0.0, 1.0, 0.0, -s, 0.0, c))
        return _at((0, 0, 0), (c, -s, 0.0, s, c, 0.0, 0.0, 0.0, 1.0))
    return _cf_multiply(_cf_multiply(turn("y", y_deg), turn("x", x_deg)), turn("z", z_deg))


class _Builder:
    """Owns the instance table of the character being assembled."""

    def __init__(self):
        self.instances: Dict[int, _Instance] = {}
        self.roots: Dict[int, _Instance] = {}

    def new(self, class_name: str, name: str, parent: Optional[_Instance], **props) -> _Instance:
        inst = _Instance(len(self.instances), class_name)
        inst.name = name
        inst.props = dict(props)
        self.instances[inst.referent] = inst
        if parent is None:
            self.roots[inst.referent] = inst
        else:
            inst.parent = parent.referent
            parent.children.append(inst)
        return inst

    def copy(self, source: _Instance, parent: _Instance) -> _Instance:
        # Referent properties would point into the asset's own table.
        props = {k: v for k, v in source.props.items() if k not in ("Part0", "Part1", "Parent")}
        inst = self.new(source.class_name, source.name, parent, **props)
        for child in source.children:
            if child.class_name in _KEEP_CLASSES:
                self.copy(child, inst)
        return inst


def _scale_type(part: _Instance) -> str:
    for child in part.children:
        if child.class_name == "StringValue" and child.name == "AvatarPartScaleType":
            value = _first_prop(child, "Value")
            if isinstance(value, str):
                return value.replace("Proportions", "")
    return "Classic"


def _original_size(part: _Instance):
    """The unscaled size stored beside a part; a few assets' own size is off."""
    for child in part.children:
        if child.class_name == "Vector3Value" and child.name == "OriginalSize":
            value = _first_prop(child, "Value")
            if isinstance(value, (list, tuple)) and len(value) == 3 and min(value) > 0:
                return [float(v) for v in value]
    return None


def _apply_scale(part: _Instance, scale: Vec3) -> None:
    """Scale a part, its mesh and everything positioned inside it."""
    size = _first_prop(part, "size", "Size") or (1.0, 1.0, 1.0)
    part.props["size"] = [size[i] * scale[i] for i in range(3)]
    part.props.pop("Size", None)
    stack = list(part.children)
    while stack:
        child = stack.pop()
        if child.class_name in ("Attachment", "Bone"):
            cf = _cf(_first_prop(child, "CFrame"))
            if cf is not None:
                child.props["CFrame"] = _at([cf[i] * scale[i] for i in range(3)], cf[3:])
            stack.extend(child.children)
        elif child.class_name == "SpecialMesh":
            for key in ("Scale", "Offset"):
                value = _first_prop(child, key)
                if value is not None:
                    child.props[key] = [value[i] * scale[i] for i in range(3)]


def _attachments(part: _Instance) -> Dict[str, list]:
    """Attachment name -> CFrame in part space (some sit on bones)."""
    found: Dict[str, list] = {}

    def walk(inst, base):
        for child in inst.children:
            if child.class_name not in ("Attachment", "Bone"):
                continue
            cf = _cf_multiply(base, _cf(_first_prop(child, "CFrame")) or _IDENTITY)
            if child.class_name == "Attachment":
                found.setdefault(child.name, cf)
            walk(child, cf)

    walk(part, _IDENTITY)
    return found


# ---------------------------------------------------------------------------
# Character assembly
# ---------------------------------------------------------------------------

def _body_colors(avatar: dict) -> Dict[str, List[float]]:
    colors = {}
    source = avatar.get("bodyColor3s") or {}
    for key, name in (
        ("head", "headColor3"), ("torso", "torsoColor3"),
        ("left_arm", "leftArmColor3"), ("right_arm", "rightArmColor3"),
        ("left_leg", "leftLegColor3"), ("right_leg", "rightLegColor3"),
    ):
        text = str(source.get(name) or "A3A2A5").lstrip("#")
        try:
            colors[key] = [int(text[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
        except ValueError:
            colors[key] = [0.639, 0.635, 0.647]
    return colors


def _r15_limbs(root_instances: List[_Instance]) -> Dict[str, _Instance]:
    """The MeshParts of one R15 body-part asset, by limb name."""
    folders = {inst.name: inst for inst in root_instances if inst.class_name == "Folder"}
    for name in ("R15ArtistIntent", "R15Fixed", "R15"):
        folder = folders.get(name)
        if folder is not None:
            limbs = {
                child.name: child for child in folder.children
                if child.class_name == "MeshPart" and child.name in _R15_PARTS
            }
            if limbs:
                return limbs
    return {}


def _default_part(builder, model, name, mesh_id, size, attachments):
    props: Dict[str, Any] = {"size": list(size)}
    if mesh_id:
        props["MeshId"] = f"rbxassetid://{mesh_id}"
    part = builder.new("MeshPart" if mesh_id else "Part", name, model, **props)
    for attachment, position in attachments.items():
        builder.new("Attachment", attachment, part, CFrame=_at(position))
    return part


def _join(builder, class_name, name, part0, part1, c0, c1):
    return builder.new(
        class_name, name, part1,
        Part0=part0.referent, Part1=part1.referent, C0=tuple(c0), C1=tuple(c1),
    )


def build_character(name: str, avatar: dict, assets: Dict[int, List[_Instance]],
                    rig_type: str, accessories: bool = True):
    """Assemble the instance tree. Returns ``(instances, roots, notes)``."""
    r15 = rig_type == "R15"
    raw_scales = avatar.get("scales") or {}
    scales = {
        "height": float(raw_scales.get("height", 1.0)),
        "width": float(raw_scales.get("width", 1.0)),
        "depth": float(raw_scales.get("depth", 1.0)),
        "head": float(raw_scales.get("head", 1.0)),
        "proportion": float(raw_scales.get("proportion", 0.0)),
        "body_type": float(raw_scales.get("bodyType", 0.0)),
    }
    colors = _body_colors(avatar)
    notes: List[str] = []

    builder = _Builder()
    model = builder.new("Model", name, None)
    builder.new("Humanoid", "Humanoid", model)
    builder.new(
        "HumanoidDescription", "HumanoidDescription", model,
        HeadColor3=colors["head"], TorsoColor3=colors["torso"],
        LeftArmColor3=colors["left_arm"], RightArmColor3=colors["right_arm"],
        LeftLegColor3=colors["left_leg"], RightLegColor3=colors["right_leg"],
    )

    worn = [
        (item, (item.get("assetType") or {}).get("name") or "", assets[item["id"]])
        for item in avatar.get("assets") or [] if item.get("id") in assets
    ]

    root_size = (
        (2.0 * scales["width"], 2.0 * scales["height"], scales["depth"]) if r15 else (2.0, 2.0, 1.0)
    )
    root = _default_part(builder, model, "HumanoidRootPart", None, root_size, {})
    root.props["Transparency"] = 1.0
    model.props["PrimaryPart"] = root.referent
    parts: Dict[str, _Instance] = {"HumanoidRootPart": root}

    # --- Body and head ------------------------------------------------------
    if r15:
        for _item, type_name, tops in worn:
            if type_name in _BODY_TYPES:
                for limb, source in _r15_limbs(tops).items():
                    if limb not in parts:
                        parts[limb] = builder.copy(source, model)
                        parts[limb].props["size"] = _original_size(source) or parts[limb].props["size"]
                        _apply_scale(parts[limb], compute_limb_scale(limb, _scale_type(source), scales))
            elif type_name in _HEAD_TYPES and "Head" not in parts:
                source = next((t for t in tops if t.class_name in ("MeshPart", "SpecialMesh")), None)
                if source is not None:
                    stored = {}
                    if source.class_name == "MeshPart":
                        head = builder.copy(source, model)
                    else:
                        # R6-style head file: a bare mesh, joints kept as values.
                        head = builder.new("Part", "Head", model, size=[1.2, 1.2, 1.2])
                        builder.copy(source, head)
                        stored = {
                            child.name: _first_prop(child, "Value") for child in source.children
                            if child.class_name == "Vector3Value"
                        }
                    head.name = "Head"
                    parts["Head"] = head
                    # Heads saved without joints still need the standard ones.
                    present = _attachments(head)
                    for attachment, position in _R15_PARTS["Head"][2].items():
                        if attachment not in present:
                            builder.new("Attachment", attachment, head,
                                        CFrame=_at(stored.get(attachment) or position))
                    _apply_scale(parts["Head"], compute_limb_scale("Head", _scale_type(source), scales))
        for limb, (mesh_id, size, attachments) in _R15_PARTS.items():
            if limb not in parts:
                part = _default_part(builder, model, limb, mesh_id, size, attachments)
                if limb == "Head":
                    part.props["TextureID"] = f"rbxassetid://{_R15_HEAD_TEXTURE}"
                _apply_scale(part, compute_limb_scale(limb, "Classic", scales))
                parts[limb] = part
        joints = []
        for joint, parent_name, child_name in _R15_JOINTS:
            key = f"{joint}RigAttachment"
            if joint == "Root":
                c0 = _at((0.0, -scales["height"], 0.0))
            else:
                c0 = _attachments(parts[parent_name]).get(key)
            c1 = _attachments(parts[child_name]).get(key)
            joints.append((
                joint, parent_name, child_name,
                c0 or _at([v * scales["height"] for v in _R15_PARTS[parent_name][2][key]]),
                c1 or _at([v * scales["height"] for v in _R15_PARTS[child_name][2][key]]),
            ))
    else:
        for part_name, (size, attachments) in _R6_PARTS.items():
            parts[part_name] = _default_part(builder, model, part_name, None, size, attachments)
        head_mesh = None
        face_texture = "rbxasset://textures/face.png"
        for _item, type_name, tops in worn:
            if type_name in _HEAD_TYPES and head_mesh is None:
                head_mesh = next((t for t in tops if t.class_name == "SpecialMesh"), None)
            elif type_name == "Face":
                decal = next((t for t in tops if t.class_name == "Decal"), None)
                face_texture = _content_to_str(_first_prop(decal, "Texture")) if decal else face_texture
            elif type_name in _BODY_TYPES:
                for top in tops:
                    if top.name != "R6":
                        continue
                    for child in top.children:
                        if child.class_name == "CharacterMesh":
                            builder.new("CharacterMesh", child.name, model, **child.props)
        if head_mesh is not None:
            builder.copy(head_mesh, parts["Head"])
        else:
            builder.new("SpecialMesh", "Mesh", parts["Head"], MeshType=0, MeshId="",
                        Scale=[1.25, 1.25, 1.25])
        if head_mesh is None or not _content_to_str(_first_prop(head_mesh, "TextureId")):
            builder.new("Decal", "face", parts["Head"], Texture=face_texture, Face=_FACE_NORMAL_ID)
        joints = [
            (joint, parent, child, _at(c0, rot), _at(c1, rot))
            for joint, parent, child, c0, c1, rot in _R6_JOINTS
        ]

    for part_name, part in parts.items():
        color = colors.get(_LIMB_COLOR_KEYS.get(part_name, ""))
        if color:
            part.props["Color3uint8"] = tuple(int(round(c * 255)) for c in color)

    world: Dict[str, list] = {"HumanoidRootPart": list(_IDENTITY)}
    for joint, parent_name, child_name, c0, c1 in joints:
        _join(builder, "Motor6D", joint, parts[parent_name], parts[child_name], c0, c1)
        world[child_name] = _cf_multiply(_cf_multiply(world[parent_name], c0), _inverse(c1))

    # --- Clothing -----------------------------------------------------------
    has_shirt = has_pants = has_tshirt = False
    for _item, type_name, tops in worn:
        if type_name not in ("Shirt", "Pants", "TShirt"):
            continue
        for top in tops:
            if top.class_name == "Shirt" and not has_shirt:
                builder.new("Shirt", "Shirt", model, **top.props)
                has_shirt = True
            elif top.class_name == "Pants" and not has_pants:
                builder.new("Pants", "Pants", model, **top.props)
                has_pants = True
            elif top.class_name == "ShirtGraphic" and not has_tshirt:
                builder.new("ShirtGraphic", "Shirt Graphic", model, **top.props)
                has_tshirt = True
    if avatar.get("defaultShirtApplied") and not has_shirt:
        builder.new("Shirt", "Shirt", model, ShirtTemplate=_DEFAULT_SHIRT)
    if avatar.get("defaultPantsApplied") and not has_pants:
        builder.new("Pants", "Pants", model, PantsTemplate=_DEFAULT_PANTS)

    # --- Accessories --------------------------------------------------------
    sockets: Dict[str, Tuple[str, list]] = {}
    for part_name, part in parts.items():
        for attachment, cf in _attachments(part).items():
            if not attachment.endswith("RigAttachment"):
                sockets.setdefault(attachment, (part_name, cf))
    for item, _type_name, tops in worn if accessories else ():
        source = next((t for t in tops if t.class_name in ("Accessory", "Hat")), None)
        if source is None:
            continue
        label = item.get("name") or source.name
        handle_source = next((c for c in source.children if c.name == "Handle"), None)
        if handle_source is None:
            notes.append(f"{label} (no mesh)")
            continue
        layered = _find_descendant_of_class(handle_source, "WrapLayer") is not None
        if layered and not r15:
            notes.append(f"{label} (3D clothing needs R15)")
            continue
        accessory = builder.new("Accessory", source.name, model)
        handle = builder.copy(handle_source, accessory)

        own = _attachments(handle)
        socket = next((n for n in own if n in sockets), None)
        if socket is not None:
            limb = sockets[socket][0]
        else:
            limb = "Head"
        meta = item.get("meta") or {}
        fit = meta.get("scale") or {}
        fit_scale = tuple(float(fit.get(axis, 1.0)) for axis in "XYZ")
        # 3D clothing keeps its size: it is fitted to the body by its cage.
        limb_scale = (1.0, 1.0, 1.0)
        if r15 and not layered:
            limb_scale = compute_limb_scale(limb, _scale_type(handle_source), scales)
        _apply_scale(handle, tuple(limb_scale[i] * fit_scale[i] for i in range(3)))

        if socket is not None:
            c0 = sockets[socket][1]
            c1 = _attachments(handle)[socket]
        else:
            # No attachment (old hats, some 3D clothing): Roblox pins the
            # AttachmentPoint half a stud above the head's centre.
            c0 = _at((0.0, 0.5, 0.0))
            point = _cf(_first_prop(source, "AttachmentPoint")) or _IDENTITY
            c1 = _at([point[i] * limb_scale[i] for i in range(3)], point[3:])
        move, turn = meta.get("position") or {}, meta.get("rotation") or {}
        if move or turn:
            # The wearer's own adjustment: slide along the body, then turn the
            # item around its centre (not around the attachment point).
            offset = _inverse(c1)
            spin = _orientation(*(float(turn.get(axis, 0.0)) for axis in "XYZ"))
            placed = _cf_multiply(spin, _at((0, 0, 0), offset[3:]))
            for i, axis in enumerate("XYZ"):
                placed[i] = offset[i] + float(move.get(axis, 0.0)) * limb_scale[i]
            c1 = _inverse(placed)
        _join(builder, "Weld", "AccessoryWeld", parts[limb], handle, c0, c1)
        world[handle.referent] = _cf_multiply(_cf_multiply(world[limb], c0), _inverse(c1))

    # --- Stand the character on the ground at the origin ---------------------
    feet = ("LeftFoot", "RightFoot") if r15 else ("Left Leg", "Right Leg")
    lowest = min(world[n][1] - parts[n].props["size"][1] / 2.0 for n in feet)
    for key, cf in world.items():
        part = parts[key] if isinstance(key, str) else builder.instances[key]
        part.props["CFrame"] = (cf[0], cf[1] - lowest, *cf[2:])
    return builder.instances, builder.roots, notes


def load_avatar(user: str, rig_type: str = "AVATAR", accessories: bool = True,
                auth_headers: Optional[dict] = None) -> Dict[str, Any]:
    """Look up ``user`` and return importer metadata for their character.

    ``rig_type`` is "R6", "R15", or "AVATAR" for the type the user wears.
    Problems that only cost one item are listed under ``avatar_notes``.
    """
    _require_online_access("look up a Roblox avatar")
    user_id, name = lookup_user(user)
    avatar = _get_json(_AVATAR_URL.format(user_id))
    if rig_type not in ("R6", "R15"):
        rig_type = "R6" if avatar.get("playerAvatarType") == "R6" else "R15"

    wanted = {}
    notes: List[str] = []
    for item in avatar.get("assets") or []:
        type_name = (item.get("assetType") or {}).get("name") or ""
        if type_name.endswith("Animation") or type_name == "Gear":
            continue
        if type_name.endswith("Makeup"):
            notes.append(f"{item.get('name')} (makeup isn't supported)")
            continue
        is_accessory = type_name == "Hat" or type_name.endswith("Accessory")
        if is_accessory and not accessories:
            continue
        asset_format = ""
        if rig_type == "R15" and is_accessory:
            asset_format = "avatar_meshpart_accessory"
        elif rig_type == "R15" and type_name in _HEAD_TYPES:
            asset_format = "avatar_meshpart_head"
        wanted[int(item["id"])] = (item.get("name") or str(item["id"]), asset_format)

    assets: Dict[int, List[_Instance]] = {}
    if wanted:
        with ThreadPoolExecutor(max_workers=_DOWNLOAD_WORKERS) as pool:
            jobs = {
                asset_id: pool.submit(_download_asset, asset_id, fmt, auth_headers or {})
                for asset_id, (_label, fmt) in wanted.items()
            }
        for asset_id, job in jobs.items():
            label = wanted[asset_id][0]
            try:
                _instances, roots = _parse_chunks(job.result())
                assets[asset_id] = list(roots.values())
            except RbxmError:
                notes.append(f"{label} (unreadable)")
            except Exception as exc:  # noqa: BLE001 - one missing item is not fatal
                print(f"[RbxAvatar] '{label}' ({asset_id}) not downloaded: {exc}")
                needs_login = getattr(exc, "code", None) in (401, 403) and not auth_headers
                notes.append(f"{label} ({'log in to Roblox to get it' if needs_login else 'not available'})")

    instances, roots, build_notes = build_character(name, avatar, assets, rig_type, accessories)
    meta = parse_instances(instances, roots)
    meta["rigName"] = name
    meta["avatar_notes"] = notes + build_notes
    meta["avatar_rig_type"] = rig_type
    return meta
