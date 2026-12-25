# SPDX-License-Identifier: GPL-3.0-or-later — SmartSPOT image, see image/PROVENANCE.md
"""Flattened device trees (.dtb, .dtbo), read and written in Python alone: what image/checks/payload.py needs
to look at the sound overlays of an image and at the device trees of the boards it is for, without dtc.

    tree = parse(data)                  a Node; tree.find("/__symbols__"), node.props["compatible"]
    strings(value), cells(value)        a property as its strings / its 32-bit cells
    unresolved(overlay, base)           the labels an overlay needs (__fixups__) that the base tree does not have
    encode(tree)                        bytes of a .dtb (for the tests)

The format: the Devicetree Specification, chapter 5 (header, structure block, strings block).
"""
import struct

MAGIC = 0xD00DFEED
BEGIN_NODE, END_NODE, PROP, NOP, END = 1, 2, 3, 4, 9


class Node:
    def __init__(self, name=""):
        self.name = name
        self.props = {}             # name -> bytes, in the order they came
        self.children = []

    def child(self, name):
        for c in self.children:
            if c.name == name:
                return c
        return None

    def find(self, path):
        """The node at an absolute path ("/", "/soc/i2s@7e203000"), or None."""
        node = self
        for part in [p for p in path.split("/") if p]:
            node = node.child(part)
            if node is None:
                return None
        return node

    def walk(self, path=""):
        """(path, node) of this node and every one under it."""
        here = path or "/"
        yield here, self
        for c in self.children:
            yield from c.walk((path if path else "") + "/" + c.name)


def _cstr(data, at):
    end = data.index(b"\0", at)
    return data[at:end].decode("ascii", "replace"), end + 1


def parse(data):
    """The tree of a .dtb or .dtbo; ValueError when it is not one."""
    if len(data) < 40:
        raise ValueError("too short for a device tree")
    magic, total, off_struct, off_strings, _rsv, version, _last, _cpu, size_strings, size_struct = struct.unpack_from(">10I", data, 0)
    if magic != MAGIC or total > len(data) or version < 16:
        raise ValueError("not a flattened device tree (magic %08x, version %d)" % (magic, version))
    strings_block = data[off_strings:off_strings + size_strings]
    pos, end = off_struct, off_struct + size_struct
    stack, root = [], None
    while pos < end:
        token, = struct.unpack_from(">I", data, pos)
        pos += 4
        if token == BEGIN_NODE:
            name, after = _cstr(data, pos)
            pos = (after + 3) & ~3
            node = Node(name)
            if stack:
                stack[-1].children.append(node)
            elif root is None:
                root = node
            else:
                raise ValueError("a second root node")
            stack.append(node)
        elif token == END_NODE:
            if not stack:
                raise ValueError("an end without a node")
            stack.pop()
        elif token == PROP:
            length, nameoff = struct.unpack_from(">II", data, pos)
            pos += 8
            if not stack:
                raise ValueError("a property outside of a node")
            name, _ = _cstr(strings_block, nameoff)
            stack[-1].props[name] = bytes(data[pos:pos + length])
            pos = (pos + length + 3) & ~3
        elif token == NOP:
            continue
        elif token == END:
            break
        else:
            raise ValueError("unknown token %d at %d" % (token, pos - 4))
    if root is None or stack:
        raise ValueError("the structure block is not whole")
    return root


def strings(value):
    """A property's strings (NUL-separated)."""
    if not value:
        return []
    return [s.decode("utf-8", "replace") for s in value.rstrip(b"\0").split(b"\0")]


def cells(value):
    """A property's 32-bit cells."""
    if len(value) % 4:
        raise ValueError("not a list of cells")
    return list(struct.unpack(">%dI" % (len(value) // 4), value))


def symbols(tree):
    """{label: path} of a tree's __symbols__."""
    node = tree.find("/__symbols__")
    return {k: strings(v)[0] for k, v in node.props.items() if strings(v)} if node else {}


def fixups(overlay):
    """{label: ["path:property:offset", ...]} of an overlay's __fixups__: the labels it needs from the base tree."""
    node = overlay.find("/__fixups__")
    return {k: strings(v) for k, v in node.props.items()} if node else {}


def unresolved(overlay, base):
    """The labels the overlay needs that the base tree does not have (the firmware could not apply it)."""
    have = symbols(base)
    return sorted(label for label in fixups(overlay) if label not in have)


def encode(tree):
    """The bytes of a .dtb of this tree (version 17; no memory reservations)."""
    names, strs = {}, bytearray()

    def name_off(name):
        if name not in names:
            names[name] = len(strs)
            strs.extend(name.encode("ascii") + b"\0")
        return names[name]

    body = bytearray()

    def put(node):
        body.extend(struct.pack(">I", BEGIN_NODE))
        raw = node.name.encode("ascii") + b"\0"
        body.extend(raw + b"\0" * (-len(raw) % 4))
        for k, v in node.props.items():
            body.extend(struct.pack(">III", PROP, len(v), name_off(k)))
            body.extend(v + b"\0" * (-len(v) % 4))
        for c in node.children:
            put(c)
        body.extend(struct.pack(">I", END_NODE))

    put(tree)
    body.extend(struct.pack(">I", END))
    rsv = b"\0" * 16
    off_rsv = 40
    off_struct = off_rsv + len(rsv)
    off_strings = off_struct + len(body)
    total = off_strings + len(strs)
    head = struct.pack(">10I", MAGIC, total, off_struct, off_strings, off_rsv, 17, 16, 0, len(strs), len(body))
    return head + rsv + bytes(body) + bytes(strs)


def string_prop(*values):
    """bytes of a string-list property (for the tests)."""
    return b"".join(v.encode("utf-8") + b"\0" for v in values)


def cell_prop(*values):
    """bytes of a cell-list property (for the tests)."""
    return struct.pack(">%dI" % len(values), *values)
