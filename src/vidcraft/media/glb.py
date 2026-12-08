"""Bounded validation of self-contained glTF 2.0 binary scene assets."""
from __future__ import annotations

import io
import json
import struct
from pathlib import Path

from PIL import Image
from pydantic import BaseModel

from vidcraft.domain.errors import err

GLB_MIME = "model/gltf-binary"
MAX_MODEL_BYTES = 16 * 1024 * 1024
_MAX_JSON_BYTES = 1024 * 1024
_MAX_DECODED_TEXELS = 24_000_000
_SUPPORTED_EXTENSIONS = frozenset({
    "KHR_materials_unlit", "KHR_texture_transform", "KHR_materials_emissive_strength",
})
_IMAGE_MIMES = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
_LIST_LIMITS = {
    "accessors": 1024, "animations": 16, "bufferViews": 1024, "images": 24,
    "materials": 128, "meshes": 64, "nodes": 256, "scenes": 16, "textures": 32,
}


class GlbInfo(BaseModel, frozen=True):
    mime: str = GLB_MIME
    format: str = "GLB"
    mesh_count: int
    triangle_count: int
    texture_count: int
    animation_count: int


def _invalid(reason: str):
    return err("MEDIA", f"Unsupported GLB: {reason}",
               suggestions=[{"hint": "export a self-contained, uncompressed glTF 2.0 .glb"}])


def _whole(value: object, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError("invalid integer field")
    return value


def _at(items: list, index: object):
    return items[_whole(index)]


def _objects(doc: dict, name: str, limit: int) -> list[dict]:
    items = doc.get(name, [])
    if not isinstance(items, list) or len(items) > limit or any(not isinstance(x, dict) for x in items):
        raise ValueError(f"invalid or oversized {name}")
    return items


def _chunks(data: bytes) -> tuple[dict, memoryview]:
    if not 28 <= len(data) <= MAX_MODEL_BYTES:
        raise ValueError("file is empty or exceeds 16 MiB")
    magic, version, length = struct.unpack_from("<4sII", data)
    size, kind = struct.unpack_from("<I4s", data, 12)
    offset = 20 + size
    if ((magic, version, length) != (b"glTF", 2, len(data)) or kind != b"JSON"
            or size % 4 or not 0 < size <= _MAX_JSON_BYTES or offset + 8 > len(data)):
        raise ValueError("invalid GLB 2.0 header or JSON chunk")
    bin_size, bin_kind = struct.unpack_from("<I4s", data, offset)
    if bin_kind != b"BIN\0" or bin_size % 4 or offset + 8 + bin_size != len(data):
        raise ValueError("expected one embedded binary chunk")
    doc = json.loads(data[20:offset])
    if not isinstance(doc, dict) or doc.get("asset", {}).get("version") != "2.0":
        raise ValueError("expected glTF 2.0 metadata")
    return doc, memoryview(data)[offset + 8:]


def _texture_pixels(images: list[dict], views: list[tuple[int, int]], binary: memoryview) -> None:
    texels = 0
    for entry in images:
        if "uri" in entry or entry.get("mimeType") not in _IMAGE_MIMES:
            raise ValueError("textures must be embedded PNG, JPEG or WebP")
        offset, length = _at(views, entry.get("bufferView"))
        with Image.open(io.BytesIO(binary[offset:offset + length])) as image:
            texels += image.width * image.height
            if (image.format != _IMAGE_MIMES[entry["mimeType"]] or max(image.size) > 4096
                    or texels > _MAX_DECODED_TEXELS or getattr(image, "is_animated", False)):
                raise ValueError("texture format, size or total texels exceed the supported bounds")
            image.verify()


def inspect_glb(data: bytes) -> GlbInfo:
    """Reject external dependencies and bound the work before browser decode."""
    try:
        doc, binary = _chunks(data)
        extensions = set(doc.get("extensionsUsed", [])) | set(doc.get("extensionsRequired", []))
        if extensions - _SUPPORTED_EXTENSIONS or doc.get("skins"):
            raise ValueError("unsupported glTF extensions or skinned model")
        tables = {key: _objects(doc, key, limit) for key, limit in _LIST_LIMITS.items()}
        buffers = _objects(doc, "buffers", 1)
        if (len(buffers) != 1 or "uri" in buffers[0]
                or not 0 <= len(binary) - _whole(buffers[0].get("byteLength"), minimum=1) <= 3):
            raise ValueError("only one embedded GLB buffer is supported")
        views = []
        for view in tables["bufferViews"]:
            offset = _whole(view.get("byteOffset", 0))
            length = _whole(view.get("byteLength"), minimum=1)
            if view.get("buffer") != 0 or offset + length > buffers[0]["byteLength"]:
                raise ValueError("buffer view is outside the GLB buffer")
            views.append((offset, length))
        accessors = tables["accessors"]
        counts = []
        total = 0
        components = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}
        sizes = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
        for accessor in accessors:
            count = _whole(accessor.get("count"), minimum=1)
            total += count
            if "sparse" in accessor or total > 2_500_000:
                raise ValueError("sparse or oversized geometry and animation")
            index = _whole(accessor.get("bufferView"))
            _, length = _at(views, index)
            item = components[str(accessor.get("type"))] * sizes[_whole(accessor.get("componentType"))]
            stride = _whole(tables["bufferViews"][index].get("byteStride", item), minimum=item)
            if _whole(accessor.get("byteOffset", 0)) + (count - 1) * stride + item > length:
                raise ValueError("accessor extends past its buffer view")
            counts.append(count)
        triangles = []
        primitives = 0
        for mesh in tables["meshes"]:
            count = 0
            for primitive in _objects(mesh, "primitives", 128):
                primitives += 1
                if primitive.get("mode", 4) != 4 or primitive.get("targets"):
                    raise ValueError("only triangle meshes without morph targets are supported")
                pos = primitive.get("attributes", {}).get("POSITION")
                index = primitive.get("indices", pos)
                if _at(accessors, pos).get("type") != "VEC3":
                    raise ValueError("mesh has no three-dimensional position accessor")
                count += _at(counts, index) // 3
            triangles.append(count)
        parents: set[int] = set()
        graph = []
        visible_triangles = 0
        for node in tables["nodes"]:
            children = node.get("children", [])
            if not isinstance(children, list) or len(children) > 256:
                raise ValueError("invalid node hierarchy")
            edges = []
            for raw in children:
                child = _whole(raw)
                _at(tables["nodes"], child)
                if child in parents:
                    raise ValueError("node has multiple parents")
                parents.add(child)
                edges.append(child)
            graph.append(edges)
            if "mesh" in node:
                visible_triangles += _at(triangles, node["mesh"])
        seen: set[int] = set()
        pending = list(set(range(len(graph))) - parents)
        while pending:
            root = pending.pop()
            seen.add(root)
            pending.extend(graph[root])
        if len(seen) != len(graph):
            raise ValueError("cyclic node hierarchy")
        for scene in tables["scenes"]:
            roots = scene.get("nodes", [])
            if (not isinstance(roots, list) or len(roots) > len(graph)
                    or len(set(roots)) != len(roots) or any(root in parents for root in roots)):
                raise ValueError("invalid scene roots")
            for root in roots:
                _at(graph, root)
        if not tables["scenes"] or not 0 < visible_triangles <= 300_000 or primitives > 256:
            raise ValueError("scene has no renderable triangles or exceeds the geometry budget")
        _at(tables["scenes"], doc.get("scene", 0))
        _texture_pixels(tables["images"], views, binary)
        return GlbInfo(mesh_count=len(triangles), triangle_count=visible_triangles,
                       texture_count=len(tables["images"]), animation_count=len(tables["animations"]))
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError, RecursionError,
            Image.DecompressionBombError, struct.error) as exc:
        reason = str(exc) if type(exc) is ValueError else "invalid container or scene data"
        raise _invalid(reason) from None


def read_glb(path: Path) -> bytes:
    with path.open("rb") as handle:
        return handle.read(MAX_MODEL_BYTES + 1)
