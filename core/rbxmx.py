"""
Reader for Roblox XML models and places (.rbxmx / .rbxlx).

Produces the same instance tree and property value shapes as the binary
reader in ``core.rbxm`` (``_parse_chunks``), so everything built on it
(``parse_rbxm``, the weapon importer, clothing) handles XML files unchanged:

  string/ProtectedString -> str        BinaryString / SharedString -> bytes
  bool -> bool                          int/int64/token/BrickColor -> int
  float/double -> float                 Vector3 -> [x, y, z]; Vector2 -> [x, y]
  Color3 -> [r, g, b]                   Color3uint8 -> (r, g, b) ints
  CoordinateFrame -> (x, y, z, r00..r22)
  Ref -> referent int (-1 for null)     Content -> URI str ("" when empty)
  NumberSequence -> [[t, v, e], ...]    ColorSequence -> [[t, [r, g, b], e], ...]
  NumberRange -> [min, max]

Studio's XML writer stores a part's colour as ``Color`` (Color3 floats) while
the binary format uses ``Color3uint8``; the latter is filled in from the
former so the part importer sees the same thing either way.
"""

import base64
import math
import xml.etree.ElementTree as ET

XML_MAGIC = b"<roblox"

_BASE_PART_CLASSES = frozenset({
    "Part", "MeshPart", "WedgePart", "CornerWedgePart", "UnionOperation",
    "NegateOperation", "PartOperation", "PartOperationAsset", "TrussPart",
    "SpawnLocation", "Seat", "VehicleSeat", "SkateboardPlatform",
})

_CF_KEYS = ("X", "Y", "Z", "R00", "R01", "R02", "R10", "R11", "R12", "R20", "R21", "R22")


def is_xml_model(data: bytes) -> bool:
    # Skip a BOM, whitespace, an <?xml ...?> declaration and <!-- comments -->
    # (some tools stamp a comment before the root element).
    head = bytes(data[:8192])
    pos = 0
    if head.startswith(b"\xef\xbb\xbf"):
        pos = 3
    while True:
        while pos < len(head) and head[pos] in b" \t\r\n":
            pos += 1
        if head.startswith(b"<?", pos):
            end = head.find(b"?>", pos)
        elif head.startswith(b"<!--", pos):
            end = head.find(b"-->", pos)
        else:
            break
        if end < 0:
            return False
        pos = end + (2 if head[end:end + 2] == b"?>" else 3)
    return head.startswith(XML_MAGIC, pos) and not head.startswith(b"<roblox!", pos)


def _f(text):
    if text is None:
        return 0.0
    t = text.strip()
    try:
        return float(t)
    except ValueError:
        low = t.lower()
        if low in ("inf", "+inf", "infinity"):
            return math.inf
        if low in ("-inf", "-infinity"):
            return -math.inf
        if low == "nan":
            return math.nan
        return 0.0


def _i(text):
    try:
        return int(text.strip())
    except (AttributeError, ValueError):
        return int(_f(text))


def _child_floats(elem, keys):
    out = []
    for key in keys:
        c = elem.find(key)
        out.append(_f(c.text if c is not None else None))
    return out


def _b64(text):
    if not text:
        return b""
    try:
        return base64.b64decode("".join(text.split()))
    except (ValueError, TypeError):
        return b""


def _content(elem):
    for c in elem:
        tag = c.tag.lower()
        if tag in ("url", "uri"):
            return (c.text or "").strip()
        if tag == "null":
            return ""
    return (elem.text or "").strip()


def _numbers(text):
    return [_f(t) for t in (text or "").split()]


def _convert(elem, shared, refs):
    """Return (handled, value) for one property element."""
    tag = elem.tag
    text = elem.text
    if tag in ("string", "ProtectedString"):
        return True, text or ""
    if tag == "bool":
        return True, (text or "").strip().lower() == "true"
    if tag in ("int", "int64", "token", "BrickColor"):
        return True, _i(text or "0")
    if tag in ("float", "double"):
        return True, _f(text)
    if tag == "Vector3":
        return True, _child_floats(elem, ("X", "Y", "Z"))
    if tag == "Vector2":
        return True, _child_floats(elem, ("X", "Y"))
    if tag == "Color3":
        if elem.find("R") is not None:
            return True, _child_floats(elem, ("R", "G", "B"))
        packed = _i(text or "0")  # very old files: packed 0xAARRGGBB
        return True, [((packed >> 16) & 255) / 255.0, ((packed >> 8) & 255) / 255.0, (packed & 255) / 255.0]
    if tag == "Color3uint8":
        packed = _i(text or "0")
        return True, ((packed >> 16) & 255, (packed >> 8) & 255, packed & 255)
    if tag in ("CoordinateFrame", "CFrame"):
        return True, tuple(_child_floats(elem, _CF_KEYS))
    if tag == "OptionalCoordinateFrame":
        inner = elem.find("CFrame")
        return True, tuple(_child_floats(inner, _CF_KEYS)) if inner is not None else None
    if tag == "Ref":
        key = (text or "").strip()
        return True, ("__ref__", key)
    if tag == "Content":
        return True, _content(elem)
    if tag == "BinaryString":
        return True, _b64(text)
    if tag == "SharedString":
        return True, ("__shared__", (text or "").strip())
    if tag == "NumberSequence":
        v = _numbers(text)
        return True, [[v[i], v[i + 1], v[i + 2]] for i in range(0, len(v) - 2, 3)]
    if tag == "ColorSequence":
        v = _numbers(text)
        return True, [[v[i], [v[i + 1], v[i + 2], v[i + 3]], v[i + 4]] for i in range(0, len(v) - 4, 5)]
    if tag == "NumberRange":
        v = _numbers(text)
        return True, [v[0] if v else 0.0, v[1] if len(v) > 1 else (v[0] if v else 0.0)]
    return False, None


def parse_xml_instances(data, instance_cls, props_classes, max_instances):
    """Parse .rbxmx/.rbxlx bytes into ``(instances, roots)`` like ``_parse_chunks``."""
    try:
        root = ET.fromstring(bytes(data))
    except ET.ParseError as exc:
        raise ValueError(f"invalid Roblox XML: {exc}") from exc
    if root.tag != "roblox":
        raise ValueError("not a Roblox XML model (root element is not <roblox>)")

    shared = {}
    for table in root.iter("SharedStrings"):
        for s in table.findall("SharedString"):
            key = s.get("md5") or s.get("key") or ""
            shared[key] = _b64(s.text)

    instances = {}
    ref_ids = {}
    pending_refs = []
    pending_shared = []

    def visit(item, parent_ref):
        if len(instances) >= max_instances:
            raise ValueError("model has too many instances to import")
        class_name = item.get("class") or ""
        key = item.get("referent") or f"__anon{len(instances)}"
        ref = ref_ids.setdefault(key, len(ref_ids))
        inst = instance_cls(ref, class_name)
        inst.parent = parent_ref
        instances[ref] = inst
        props = item.find("Properties")
        keep = class_name in props_classes
        if props is not None:
            for p in props:
                name = p.get("name")
                if not name:
                    continue
                if name == "Name":
                    inst.name = p.text or ""
                    continue
                if not keep:
                    continue
                handled, value = _convert(p, shared, ref_ids)
                if not handled:
                    continue
                if name in ("AttributesSerialize", "Attributes") and isinstance(value, (bytes, bytearray)):
                    inst.props["Attributes"] = bytes(value)
                    continue
                if isinstance(value, tuple) and len(value) == 2 and value[0] == "__ref__":
                    pending_refs.append((inst, name, value[1]))
                    continue
                if isinstance(value, tuple) and len(value) == 2 and value[0] == "__shared__":
                    pending_shared.append((inst, name, value[1]))
                    continue
                inst.props[name] = value
            if keep and class_name in _BASE_PART_CLASSES and "Color3uint8" not in inst.props:
                color = inst.props.get("Color")
                if isinstance(color, list) and len(color) == 3:
                    inst.props["Color3uint8"] = tuple(
                        max(0, min(255, int(round(c * 255)))) for c in color
                    )
        for child in item.findall("Item"):
            visit(child, ref)

    for item in root.findall("Item"):
        visit(item, None)

    for inst, name, key in pending_refs:
        inst.props[name] = ref_ids.get(key, -1) if key and key.lower() not in ("null", "nil") else -1
    for inst, name, key in pending_shared:
        if key in shared:
            inst.props[name] = shared[key]

    roots = {}
    for ref, inst in instances.items():
        parent = instances.get(inst.parent) if inst.parent is not None else None
        if parent is not None:
            parent.children.append(inst)
        else:
            roots[ref] = inst
    return instances, roots
