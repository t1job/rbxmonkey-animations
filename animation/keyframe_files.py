"""
Read Roblox KeyframeSequence animations from .rbxm (binary) and .rbxmx (XML) files.

Each KeyframeSequence becomes the same payload the Studio live-sync sends
(``{"t": length, "kfs": [{"t": time, "kf": {pose_name: [cf12, style, direction]}}]}``)
so it can be applied with ``server.requests.import_animation_data`` and works on any
rig built by "Generate Armature" (R6, R15 or custom Motor6D rigs).

Pure Python: no bpy imports, so it can be tested outside Blender.
"""

import os
import struct
import xml.etree.ElementTree as ET

ANIMATION_EXTENSIONS = (".rbxm", ".rbxmx")

# Enum.PoseEasingStyle / Enum.PoseEasingDirection values -> names used by the importer.
EASING_STYLES = {0: "Linear", 1: "Constant", 2: "Elastic", 3: "Cubic", 4: "Bounce", 5: "CubicV2"}
EASING_DIRECTIONS = {0: "In", 1: "Out", 2: "InOut"}

_IDENTITY_CF = (0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)

# Binary CFrame compact rotation ids (row-major 3x3 matrices).
_SPECIAL_ROT = {
    2: (1, 0, 0, 0, 1, 0, 0, 0, 1), 3: (1, 0, 0, 0, 0, -1, 0, 1, 0), 5: (1, 0, 0, 0, -1, 0, 0, 0, -1),
    6: (1, 0, 0, 0, 0, 1, 0, -1, 0), 7: (0, 1, 0, 1, 0, 0, 0, 0, -1), 9: (0, 0, 1, 1, 0, 0, 0, 1, 0),
    10: (0, -1, 0, 1, 0, 0, 0, 0, 1), 12: (0, 0, -1, 1, 0, 0, 0, -1, 0), 13: (0, 1, 0, 0, 0, 1, 1, 0, 0),
    14: (0, 0, -1, 0, 1, 0, 1, 0, 0), 16: (0, -1, 0, 0, 0, -1, 1, 0, 0), 17: (0, 0, 1, 0, -1, 0, 1, 0, 0),
    20: (-1, 0, 0, 0, 1, 0, 0, 0, -1), 21: (-1, 0, 0, 0, 0, 1, 0, 1, 0), 23: (-1, 0, 0, 0, -1, 0, 0, 0, 1),
    24: (-1, 0, 0, 0, 0, -1, 0, -1, 0), 25: (0, 1, 0, -1, 0, 0, 0, 0, 1), 27: (0, 0, -1, -1, 0, 0, 0, 1, 0),
    28: (0, -1, 0, -1, 0, 0, 0, 0, -1), 30: (0, 0, 1, -1, 0, 0, 0, -1, 0), 31: (0, 1, 0, 0, 0, -1, -1, 0, 0),
    32: (0, 0, 1, 0, 1, 0, -1, 0, 0), 34: (0, -1, 0, 0, 0, 1, -1, 0, 0), 35: (0, 0, -1, 0, -1, 0, -1, 0, 0),
}

_WANTED_CLASSES = {"KeyframeSequence", "Keyframe", "Pose"}


class AnimationFileError(ValueError):
    """Raised when a file cannot be read as a Roblox model."""


# ----------------------------------------------------------------------------
# Binary .rbxm
# ----------------------------------------------------------------------------
def _lz4_block(src, size):
    dst = bytearray()
    i, n = 0, len(src)
    while i < n:
        token = src[i]
        i += 1
        lit = token >> 4
        if lit == 15:
            while True:
                b = src[i]
                i += 1
                lit += b
                if b != 255:
                    break
        dst += src[i:i + lit]
        i += lit
        if i >= n or len(dst) >= size:
            break
        off = src[i] | (src[i + 1] << 8)
        i += 2
        ml = token & 15
        if ml == 15:
            while True:
                b = src[i]
                i += 1
                ml += b
                if b != 255:
                    break
        ml += 4
        start = len(dst) - off
        if off <= 0 or start < 0:
            raise AnimationFileError("corrupt LZ4 data")
        for k in range(ml):
            dst.append(dst[start + k])
    return bytes(dst)


def _u32s(buf, off, count):
    return [
        (buf[off + i] << 24) | (buf[off + count + i] << 16) | (buf[off + 2 * count + i] << 8) | buf[off + 3 * count + i]
        for i in range(count)
    ], off + 4 * count


def _i32s(buf, off, count):
    values, off = _u32s(buf, off, count)
    return [(x >> 1) ^ -(x & 1) for x in values], off


def _f32s(buf, off, count):
    values, off = _u32s(buf, off, count)
    out = []
    for x in values:
        x = ((x >> 1) | (x << 31)) & 0xFFFFFFFF
        out.append(struct.unpack("<f", struct.pack("<I", x))[0])
    return out, off


def _read_chunks(data):
    pos, chunks = 32, []
    while pos + 16 <= len(data):
        name = data[pos:pos + 4]
        comp_len, raw_len, _ = struct.unpack("<III", data[pos + 4:pos + 16])
        pos += 16
        body = data[pos:pos + (comp_len or raw_len)]
        pos += comp_len or raw_len
        if comp_len and body[:4] == b"\x28\xb5\x2f\xfd":
            raise AnimationFileError(
                "this .rbxm uses zstd compression, which cannot be read. "
                "Save the animations as .rbxmx (XML) from Studio instead."
            )
        chunks.append((name, body if comp_len == 0 else _lz4_block(body, raw_len)))
        if name.startswith(b"END"):
            break
    return chunks


def _parse_binary(data):
    """-> {ref: {"class", "p", "parent", "children"}} for KeyframeSequence/Keyframe/Pose only."""
    classes, inst = {}, {}
    parents = {}
    for name, d in _read_chunks(data):
        if name == b"INST":
            cid, ln = struct.unpack_from("<II", d, 0)
            cname = d[8:8 + ln].decode("utf-8", "replace")
            o = 8 + ln + 1
            count, = struct.unpack_from("<I", d, o)
            o += 4
            ids, o = _i32s(d, o, count)
            acc, refs = 0, []
            for v in ids:
                acc += v
                refs.append(acc)
            classes[cid] = (cname, refs)
            if cname in _WANTED_CLASSES:
                for r in refs:
                    inst[r] = {"class": cname, "p": {}, "parent": None, "children": []}
        elif name == b"PROP":
            cid, ln = struct.unpack_from("<II", d, 0)
            cname, refs = classes.get(cid, ("", []))
            if cname not in _WANTED_CLASSES:
                continue
            pname = d[8:8 + ln].decode("utf-8", "replace")
            o = 8 + ln
            ptype = d[o]
            o += 1
            n = len(refs)
            try:
                if ptype == 0x01:  # String
                    for r in refs:
                        length, = struct.unpack_from("<I", d, o)
                        o += 4
                        inst[r]["p"][pname] = d[o:o + length].decode("utf-8", "replace")
                        o += length
                elif ptype == 0x02:  # Bool
                    for r in refs:
                        inst[r]["p"][pname] = bool(d[o])
                        o += 1
                elif ptype == 0x03:  # Int32
                    values, o = _i32s(d, o, n)
                    for r, v in zip(refs, values):
                        inst[r]["p"][pname] = v
                elif ptype == 0x04:  # Float32
                    values, o = _f32s(d, o, n)
                    for r, v in zip(refs, values):
                        inst[r]["p"][pname] = v
                elif ptype == 0x05:  # Float64
                    for r in refs:
                        inst[r]["p"][pname] = struct.unpack_from("<d", d, o)[0]
                        o += 8
                elif ptype == 0x12:  # Enum (token)
                    values, o = _u32s(d, o, n)
                    for r, v in zip(refs, values):
                        inst[r]["p"][pname] = v
                elif ptype == 0x10:  # CFrame
                    rots = []
                    for _ in refs:
                        rid = d[o]
                        o += 1
                        if rid == 0:
                            rots.append(struct.unpack_from("<9f", d, o))
                            o += 36
                        elif rid in _SPECIAL_ROT:
                            rots.append(_SPECIAL_ROT[rid])
                        else:
                            raise AnimationFileError("unknown CFrame rotation id 0x%02x" % rid)
                    xs, o = _f32s(d, o, n)
                    ys, o = _f32s(d, o, n)
                    zs, o = _f32s(d, o, n)
                    for k, r in enumerate(refs):
                        inst[r]["p"][pname] = (xs[k], ys[k], zs[k]) + tuple(float(v) for v in rots[k])
            except (struct.error, IndexError):
                raise AnimationFileError("corrupt property %r on %s" % (pname, cname))
        elif name == b"PRNT":
            o = 1
            count, = struct.unpack_from("<I", d, o)
            o += 4
            children, o = _i32s(d, o, count)
            parent_ids, o = _i32s(d, o, count)
            a = b = 0
            for c, p in zip(children, parent_ids):
                a += c
                b += p
                parents[a] = b
    for ref, parent in parents.items():
        if ref in inst and parent in inst:
            inst[ref]["parent"] = parent
            inst[parent]["children"].append(ref)
    return inst


# ----------------------------------------------------------------------------
# XML .rbxmx
# ----------------------------------------------------------------------------
_CF_KEYS = ("X", "Y", "Z", "R00", "R01", "R02", "R10", "R11", "R12", "R20", "R21", "R22")


def _parse_xml(data):
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise AnimationFileError("invalid .rbxmx XML: %s" % exc)
    inst = {}
    counter = [0]

    def walk(item, parent):
        counter[0] += 1
        rid = counter[0]
        props = {}
        pe = item.find("Properties")
        if pe is not None:
            for p in pe:
                name = p.get("name")
                try:
                    if p.tag in ("CoordinateFrame", "CFrame"):
                        props[name] = tuple(float(p.findtext(k, "0")) for k in _CF_KEYS)
                    elif p.tag == "bool":
                        props[name] = (p.text or "").strip().lower() == "true"
                    elif p.tag in ("float", "double"):
                        props[name] = float(p.text or 0)
                    elif p.tag in ("token", "int", "int64"):
                        props[name] = int(float(p.text or 0))
                    elif p.tag in ("string", "ProtectedString"):
                        props[name] = p.text or ""
                except ValueError:
                    pass
        inst[rid] = {"class": item.get("class"), "p": props, "parent": parent, "children": []}
        if parent is not None:
            inst[parent]["children"].append(rid)
        for child in item.findall("Item"):
            walk(child, rid)

    for item in root.findall("Item"):
        walk(item, None)
    return inst


# ----------------------------------------------------------------------------
# KeyframeSequence -> importer payload
# ----------------------------------------------------------------------------
def _enum_name(value, table, default):
    if isinstance(value, str):
        return value if value in table.values() else default
    try:
        return table.get(int(value), default)
    except (TypeError, ValueError):
        return default


def _sequence_to_animation(inst, seq_ref):
    seq = inst[seq_ref]
    keyframes = []
    pose_names = set()
    for kid in seq["children"]:
        k = inst[kid]
        if k["class"] != "Keyframe":
            continue
        poses = {}

        def walk(pid):
            p = inst[pid]
            if p["class"] != "Pose":
                return
            name = p["p"].get("Name", "")
            cf = p["p"].get("CFrame") or _IDENTITY_CF
            if name:
                poses[name] = [
                    [float(v) for v in cf],
                    _enum_name(p["p"].get("EasingStyle", 0), EASING_STYLES, "Linear"),
                    _enum_name(p["p"].get("EasingDirection", 0), EASING_DIRECTIONS, "In"),
                ]
                pose_names.add(name)
            for c in p["children"]:
                walk(c)

        for pid in k["children"]:
            walk(pid)
        keyframes.append({"t": float(k["p"].get("Time", 0.0)), "kf": poses})
    keyframes.sort(key=lambda kf: kf["t"])
    length = keyframes[-1]["t"] if keyframes else 0.0
    return {
        "name": seq["p"].get("Name") or "Animation",
        "loop": bool(seq["p"].get("Loop", False)),
        "priority": seq["p"].get("Priority", 0),
        "pose_names": pose_names,
        "data": {"t": length, "kfs": keyframes, "is_deform_bone_rig": False},
    }


def read_animation_file(path):
    """Return a list of animations found in one .rbxm/.rbxmx file."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] == b"<roblox!":
        inst = _parse_binary(data)
    elif data.lstrip()[:7] == b"<roblox":
        inst = _parse_xml(data)
    else:
        raise AnimationFileError("not a Roblox model file (.rbxm / .rbxmx)")
    anims = [_sequence_to_animation(inst, ref) for ref, i in inst.items() if i["class"] == "KeyframeSequence"]
    for a in anims:
        a["source"] = path
    return anims


def collect_animation_files(paths=(), directory=None, recursive=False):
    """Files explicitly chosen, or every .rbxm/.rbxmx under ``directory`` when ``recursive``."""
    found = []
    if recursive and directory and os.path.isdir(directory):
        for root, dirs, files in os.walk(directory):
            dirs.sort()
            for fn in sorted(files):
                if fn.lower().endswith(ANIMATION_EXTENSIONS):
                    found.append(os.path.join(root, fn))
        return found
    seen = set()
    for p in paths:
        if p and p.lower().endswith(ANIMATION_EXTENSIONS) and os.path.isfile(p) and p not in seen:
            seen.add(p)
            found.append(p)
    return found
