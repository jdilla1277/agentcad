"""Core 3MF packaging for AgentCAD's geometry-only export."""

from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
MODEL_PART = "3D/3dmodel.model"
MODEL_REL = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"
RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
MODEL_TYPE = "application/vnd.ms-package.3dmanufacturing-3dmodel+xml"


def write_model(output_path, meshes):
    """Write indexed meshes as independent 3MF build items."""
    output_path = Path(output_path)
    model = ET.Element("model", {"xmlns": CORE, "unit": "millimeter"})
    resources = ET.SubElement(model, "resources")
    build = ET.SubElement(model, "build")

    for faces in meshes:
        coordinates = {}
        triangles = []
        for vertices, face_triangles in faces:
            # OCCT can evaluate the same seam from two faces with minute
            # round-off differences. Use 1e-9 mm precision per object.
            indices = [
                coordinates.setdefault(tuple(round(coord, 9) for coord in point), len(coordinates))
                for point in vertices
            ]
            for a, b, c in face_triangles:
                ia, ib, ic = indices[a], indices[b], indices[c]
                if ia != ib and ib != ic and ia != ic:
                    triangles.append((ia, ib, ic))
        if not triangles:
            continue

        object_id = str(len(resources) + 1)
        obj = ET.SubElement(resources, "object", {"id": object_id, "type": "model"})
        mesh = ET.SubElement(obj, "mesh")
        vertex_nodes = ET.SubElement(mesh, "vertices")
        for point in coordinates:
            ET.SubElement(vertex_nodes, "vertex", {
                axis: format(Decimal(str(coord)), "f") for axis, coord in zip("xyz", point)
            })
        triangle_nodes = ET.SubElement(mesh, "triangles")
        for triangle in triangles:
            ET.SubElement(triangle_nodes, "triangle", dict(zip(("v1", "v2", "v3"), map(str, triangle))))
        ET.SubElement(build, "item", {"objectid": object_id})

    if not len(build):
        raise ValueError("The model has no surface triangles to export.")

    types = ET.Element("Types", {"xmlns": TYPES_NS})
    ET.SubElement(types, "Default", {
        "Extension": "rels",
        "ContentType": "application/vnd.openxmlformats-package.relationships+xml",
    })
    ET.SubElement(types, "Default", {"Extension": "model", "ContentType": MODEL_TYPE})
    rels = ET.Element("Relationships", {"xmlns": RELS_NS})
    ET.SubElement(rels, "Relationship", {"Target": f"/{MODEL_PART}", "Id": "rel0", "Type": MODEL_REL})

    # Publish only the complete package. A failed export leaves an earlier
    # export at the same path usable.
    with TemporaryDirectory(prefix=".agentcad-3mf-", dir=output_path.parent) as temp:
        staged = Path(temp) / "model.3mf"
        with ZipFile(staged, "w", compression=ZIP_DEFLATED) as package:
            for name, node in (("[Content_Types].xml", types), ("_rels/.rels", rels), (MODEL_PART, model)):
                package.writestr(name, ET.tostring(node, encoding="utf-8", xml_declaration=True))
        staged.replace(output_path)


def read_model(data, *, max_bytes, max_vertices, max_triangles):
    """Reopen the core, indexed mesh subset emitted by write_model."""
    from io import BytesIO

    def read_xml(package, name):
        info = package.getinfo(name)
        if info.file_size > max_bytes:
            raise RuntimeError("Uncompressed 3MF part exceeds the validation limit.")
        return ET.fromstring(package.read(info))

    with ZipFile(BytesIO(data)) as package:
        types = read_xml(package, "[Content_Types].xml")
        rels = read_xml(package, "_rels/.rels")
        if not any(
            item.get("Extension") == "model" and item.get("ContentType") == MODEL_TYPE
            for item in types.findall(f"{{{TYPES_NS}}}Default")
        ):
            raise ValueError("Missing 3MF model content type.")
        targets = [
            rel.get("Target") for rel in rels.findall(f"{{{RELS_NS}}}Relationship")
            if rel.get("Type") == MODEL_REL and rel.get("TargetMode", "Internal") == "Internal"
        ]
        if targets != [f"/{MODEL_PART}"]:
            raise ValueError("Missing or unexpected 3MF start part.")
        model = read_xml(package, MODEL_PART)

    ns = {"m": CORE}
    if model.tag != f"{{{CORE}}}model" or model.get("requiredextensions"):
        raise RuntimeError("Only core 3MF mesh geometry is supported.")
    if model.get("unit", "millimeter") != "millimeter":
        raise RuntimeError("Only millimeter 3MF exports are supported.")
    resources = model.find("m:resources", ns)
    build = model.find("m:build", ns)
    if resources is None or build is None:
        raise ValueError("Missing 3MF resources or build.")

    objects = {}
    vertex_count = triangle_count = 0
    for obj in resources.findall("m:object", ns):
        object_id = int(obj.attrib["id"])
        if object_id <= 0 or object_id in objects:
            raise ValueError("Invalid or duplicate 3MF object ID.")
        mesh = obj.find("m:mesh", ns)
        if mesh is None:
            raise RuntimeError("Only direct 3MF meshes are supported.")
        vertices = mesh.findall("m:vertices/m:vertex", ns)
        triangles = mesh.findall("m:triangles/m:triangle", ns)
        vertex_count += len(vertices)
        triangle_count += len(triangles)
        if vertex_count > max_vertices or triangle_count > max_triangles:
            raise RuntimeError("3MF mesh size limit exceeded.")
        if not vertices or not triangles:
            raise ValueError("Empty 3MF mesh object.")
        objects[object_id] = (
            [tuple(float(v.attrib[a]) for a in "xyz") for v in vertices],
            [tuple(int(t.attrib[a]) for a in ("v1", "v2", "v3")) for t in triangles],
        )

    instances = []
    used = set()
    for item in build.findall("m:item", ns):
        object_id = int(item.attrib["objectid"])
        if "transform" in item.attrib or object_id in used:
            raise RuntimeError("Only untransformed, single-instance 3MF objects are supported.")
        instances.append(objects[object_id])
        used.add(object_id)
    if not instances or used != objects.keys():
        raise ValueError("3MF export must build each mesh object once.")
    return instances
