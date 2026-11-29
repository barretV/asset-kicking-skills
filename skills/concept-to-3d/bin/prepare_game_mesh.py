"""Turn a raw image-to-3D sculpt into a small, textured, game-ready GLB.

The generated TRELLIS/Hi3D mesh is a single untextured, multi-million-triangle
surface. This tool performs the repeatable CPU pass used by the 3D slice:

  * import the GLB in game axes;
  * decimate to a game triangle budget;
  * fit it to an exact target height and put its lowest point on the floor;
  * create a deterministic front-planar UV map;
  * bind the target's painted concept as an opaque base-colour texture;
  * export a single embedded-texture GLB plus a JSON manifest with hashes.

It deliberately does not add an outline. Outlines belong to the renderer (an
inverted hull in Three.js) or to the sprite-sheet composer, so the mesh itself
stays one clean, reusable object.

    blender -b --factory-startup --python-exit-code 1 \
      -P bin/prepare_game_mesh.py -- input.glb out.glb concept.png \
      --max-tris 24000 --height 2.4 --report out.json

The front-planar map is an intentionally conservative **donor/preview** for
this 2.5D game: the camera's readable side is the painted front, while the
silhouette and depth remain real 3D. Preserve this pre-map GLB. For the shipped
game, run `bake_game_maps.py` on it to Smart-UV unwrap and bake the base color,
AO, tangent normal and roughness maps; never bake a baked GLB again.
"""
import argparse
import hashlib
import json
import os
import sys

import bpy
from mathutils import Vector


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def import_mesh(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=os.path.abspath(path))
    meshes = [o for o in bpy.context.scene.objects if o.type == 'MESH']
    if not meshes:
        raise SystemExit(f'no mesh objects in {path}')
    bpy.ops.object.select_all(action='DESELECT')
    for o in meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    obj = bpy.context.scene.objects[meshes[0].name]
    return obj


def triangle_count(obj):
    return sum(len(p.vertices) - 2 for p in obj.data.polygons)


def decimate(obj, max_tris):
    tris = triangle_count(obj)
    if tris <= max_tris:
        return tris
    mod = obj.modifiers.new('game-decimate', 'DECIMATE')
    mod.decimate_type = 'COLLAPSE'
    mod.ratio = max(0.00001, min(1.0, max_tris / tris))
    mod.use_collapse_triangulate = True
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.modifier_apply(modifier=mod.name)
    return triangle_count(obj)


def fit(obj, height):
    bpy.context.view_layer.update()
    xs = [v.co.x for v in obj.data.vertices]
    ys = [v.co.y for v in obj.data.vertices]
    zs = [v.co.z for v in obj.data.vertices]
    lo = Vector((min(xs), min(ys), min(zs)))
    hi = Vector((max(xs), max(ys), max(zs)))
    dz = max(hi.z - lo.z, 1e-6)
    scale = height / dz
    obj.scale = (scale, scale, scale)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    bpy.context.view_layer.update()
    # Recompute after applying the scale, then floor and centre the object.
    xs = [v.co.x for v in obj.data.vertices]
    ys = [v.co.y for v in obj.data.vertices]
    zs = [v.co.z for v in obj.data.vertices]
    lo = Vector((min(xs), min(ys), min(zs)))
    hi = Vector((max(xs), max(ys), max(zs)))
    obj.location = (-(lo.x + hi.x) / 2, -(lo.y + hi.y) / 2, -lo.z)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    bpy.context.view_layer.update()
    return lo, hi


def project_uv(obj):
    """Front-planar UVs. Blender image V=0 is bottom, V=1 is top."""
    mesh = obj.data
    while mesh.uv_layers:
        mesh.uv_layers.remove(mesh.uv_layers[0])
    uv = mesh.uv_layers.new(name='GameFront')
    xs = [v.co.x for v in mesh.vertices]
    ys = [v.co.y for v in mesh.vertices]
    zs = [v.co.z for v in mesh.vertices]
    lo = Vector((min(xs), min(ys), min(zs)))
    hi = Vector((max(xs), max(ys), max(zs)))
    sx = max(hi.x - lo.x, 1e-6)
    sz = max(hi.z - lo.z, 1e-6)
    for poly in mesh.polygons:
        for li in poly.loop_indices:
            v = mesh.vertices[mesh.loops[li].vertex_index].co
            uv.data[li].uv = ((v.x - lo.x) / sx, (v.z - lo.z) / sz)
    return (sx, sz)


def textured_material(texture):
    img = bpy.data.images.load(os.path.abspath(texture), check_existing=False)
    img.colorspace_settings.name = 'sRGB'
    img.pack()
    mat = bpy.data.materials.new('GameFrontProjected')
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new('ShaderNodeOutputMaterial')
    bsdf = nt.nodes.new('ShaderNodeBsdfPrincipled')
    tex = nt.nodes.new('ShaderNodeTexImage')
    tex.image = img
    tex.interpolation = 'Linear'
    nt.links.new(tex.outputs['Color'], bsdf.inputs['Base Color'])
    bsdf.inputs['Roughness'].default_value = 0.48
    bsdf.inputs['Metallic'].default_value = 0.12
    if 'Specular IOR Level' in bsdf.inputs:
        bsdf.inputs['Specular IOR Level'].default_value = 0.35
    nt.links.new(bsdf.outputs['BSDF'], out.inputs['Surface'])
    return mat


def export(obj, out, texture):
    # Decimation can leave degenerate faces on generated sculpts. Clean them
    # before the glTF exporter sees the mesh so a game never receives a mesh
    # that Blender itself flags as invalid.
    repaired = obj.data.validate(verbose=False, clean_customdata=False)
    if repaired:
        print('MESH_VALIDATE removed invalid geometry')
    obj.data.update()
    obj.data.materials.clear()
    obj.data.materials.append(textured_material(texture))
    for p in obj.data.polygons:
        p.use_smooth = True
        p.material_index = 0
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=os.path.abspath(out),
        export_format='GLB',
        use_selection=True,
        export_apply=True,
        export_materials='EXPORT',
        export_image_format='AUTO',
        export_texcoords=True,
        export_normals=True,
        export_tangents=False,
        export_animations=False,
        export_skins=False,
        export_yup=True,
    )


def main():
    argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument('source')
    ap.add_argument('output')
    ap.add_argument('texture')
    ap.add_argument('--max-tris', type=int, default=24000)
    ap.add_argument('--height', type=float, default=2.4)
    ap.add_argument('--report')
    args = ap.parse_args(argv)

    obj = import_mesh(args.source)
    before_tris = triangle_count(obj)
    after_tris = decimate(obj, args.max_tris)
    lo, hi = fit(obj, args.height)
    uv_extent = project_uv(obj)
    export(obj, args.output, args.texture)

    bpy.context.view_layer.update()
    xs = [v.co.x for v in obj.data.vertices]
    ys = [v.co.y for v in obj.data.vertices]
    zs = [v.co.z for v in obj.data.vertices]
    report = {
        'source': os.path.abspath(args.source),
        'source_sha256': sha256(args.source),
        'output': os.path.abspath(args.output),
        'output_sha256': sha256(args.output),
        'texture': os.path.abspath(args.texture),
        'texture_sha256': sha256(args.texture),
        'triangles_before': before_tris,
        'triangles': after_tris,
        'target_height': args.height,
        'max_tris': args.max_tris,
        'bbox': {
            'min': [round(min(xs), 5), round(min(ys), 5), round(min(zs), 5)],
            'max': [round(max(xs), 5), round(max(ys), 5), round(max(zs), 5)],
        },
        'uv_extent': [round(uv_extent[0], 5), round(uv_extent[1], 5)],
        'uv_mode': 'front-planar',
    }
    print('PREPARED', json.dumps(report))
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, 'w', encoding='utf-8') as fh:
            json.dump(report, fh, indent=2)


if __name__ == '__main__':
    main()
