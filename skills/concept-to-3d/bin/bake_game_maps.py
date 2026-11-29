"""UV-unwrap and bake a real PBR map set onto a game-budget GLB.

Inputs are the cleaned TRELLIS low mesh and an aligned higher-resolution
version of the same generation. The baked color still uses the authored
concept as its color donor, but it is projected in 3D and baked through the
new UVs; there is no separate flat top-face material.

    blender -b --factory-startup -P bake_game_maps.py -- \
      low.glb high.glb concept.png out.glb maps-dir report.json
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parents[3]


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def args():
    argv = sys.argv[sys.argv.index('--') + 1:]
    if len(argv) < 6:
        raise SystemExit('usage: low high concept out mapsdir report [--base N --normal N --ao N --roughness N]')
    paths = [Path(v) if Path(v).is_absolute() else ROOT / v for v in argv[:5]]
    path_args = paths + [Path(argv[5])]
    sizes = {'base': 2048, 'normal': 2048, 'ao': 1024, 'roughness': 1024}
    rest = argv[6:]
    while rest:
        key = rest.pop(0)
        if key not in ('--base', '--normal', '--ao', '--roughness') or not rest:
            raise SystemExit(f'bad bake option {key!r}')
        name = {'--base': 'base', '--normal': 'normal', '--ao': 'ao', '--roughness': 'roughness'}[key]
        sizes[name] = int(rest.pop(0))
        if sizes[name] not in (256, 512, 1024, 2048, 4096):
            raise SystemExit(f'unsupported {name} size {sizes[name]}')
    return path_args, sizes


def make_image(name: str, size: int):
    img = bpy.data.images.new(name, width=size, height=size, alpha=False)
    img.generated_color = (0.5, 0.5, 1.0, 1.0)
    img.file_format = 'PNG'
    return img


def surface_area(obj) -> float:
    me = obj.data
    me.calc_loop_triangles()
    total = 0.0
    for tri in me.loop_triangles:
        a, b, c = (me.vertices[i].co for i in tri.vertices)
        total += (b - a).cross(c - a).length * 0.5
    return total


def uv_coverage(obj) -> float:
    me = obj.data
    uv = me.uv_layers.active.data
    me.calc_loop_triangles()
    total = 0.0
    for tri in me.loop_triangles:
        a, b, c = (uv[i].uv for i in tri.loops)
        total += abs((b.x - a.x) * (c.y - a.y) - (c.x - a.x) * (b.y - a.y)) * 0.5
    return total


def make_material(obj, concept: Path, images: dict[str, object]):
    img = None
    for slot in obj.material_slots:
        mat = slot.material
        if not mat or not mat.use_nodes:
            continue
        for node in mat.node_tree.nodes:
            if node.type == 'TEX_IMAGE' and node.image and node.image.size[0] >= 64:
                img = node.image
                break
        if img:
            break
    if img is None:
        img = bpy.data.images.load(str(concept))
    img.colorspace_settings.name = 'sRGB'

    mat = bpy.data.materials.new('GameBakedPBR')
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new('ShaderNodeOutputMaterial')
    bsdf = nt.nodes.new('ShaderNodeBsdfPrincipled')
    nt.links.new(bsdf.outputs['BSDF'], out.inputs['Surface'])

    uvmap = nt.nodes.new('ShaderNodeUVMap')
    uvmap.uv_map = 'FrontUV'
    front = nt.nodes.new('ShaderNodeTexImage')
    front.image = img
    front.interpolation = 'Linear'
    nt.links.new(uvmap.outputs['UV'], front.inputs['Vector'])

    texco = nt.nodes.new('ShaderNodeTexCoord')
    mapping = nt.nodes.new('ShaderNodeMapping')
    mapping.inputs['Scale'].default_value = (0.92, 0.92, 0.92)
    box = nt.nodes.new('ShaderNodeTexImage')
    box.image = img
    box.projection = 'BOX'
    box.projection_blend = 0.3
    box.interpolation = 'Linear'
    nt.links.new(texco.outputs['Generated'], mapping.inputs['Vector'])
    nt.links.new(mapping.outputs['Vector'], box.inputs['Vector'])

    mix = nt.nodes.new('ShaderNodeMixRGB')
    mix.blend_type = 'MIX'
    mix.inputs['Fac'].default_value = 0.0
    nt.links.new(front.outputs['Color'], mix.inputs[1])
    nt.links.new(box.outputs['Color'], mix.inputs[2])

    noise = nt.nodes.new('ShaderNodeTexNoise')
    noise.inputs['Scale'].default_value = 1.6
    noise.inputs['Detail'].default_value = 4.0
    noise.inputs['Roughness'].default_value = 0.55
    nt.links.new(texco.outputs['Object'], noise.inputs['Vector'])
    palette = nt.nodes.new('ShaderNodeValToRGB')
    ramp = palette.color_ramp
    for i, color in enumerate(((0.86, 0.72, 0.52, 1), (0.95, 0.20, 0.03, 1), (0.04, 0.58, 0.50, 1), (0.55, 0.04, 0.52, 1))):
        pos = i / 3
        el = ramp.elements[i] if i < len(ramp.elements) else ramp.elements.new(pos)
        el.position = pos
        el.color = color
    nt.links.new(noise.outputs['Fac'], palette.inputs['Fac'])
    overlay = nt.nodes.new('ShaderNodeMixRGB')
    overlay.blend_type = 'MIX'
    overlay.inputs['Fac'].default_value = 0.12
    nt.links.new(mix.outputs['Color'], overlay.inputs[1])
    nt.links.new(palette.outputs['Color'], overlay.inputs[2])
    bright = nt.nodes.new('ShaderNodeMixRGB')
    bright.blend_type = 'MULTIPLY'
    bright.inputs['Fac'].default_value = 1.0
    bright.inputs[2].default_value = (1.15, 1.15, 1.15, 1)
    nt.links.new(overlay.outputs['Color'], bright.inputs[1])
    saturate = nt.nodes.new('ShaderNodeHueSaturation')
    saturate.inputs['Saturation'].default_value = 1.35
    nt.links.new(bright.outputs['Color'], saturate.inputs['Color'])
    nt.links.new(saturate.outputs['Color'], bsdf.inputs['Base Color'])

    rough_ramp = nt.nodes.new('ShaderNodeValToRGB')
    rr = rough_ramp.color_ramp
    rr.elements[0].position = 0.0
    rr.elements[0].color = (0.28, 0.28, 0.28, 1)
    rr.elements[1].position = 1.0
    rr.elements[1].color = (0.82, 0.82, 0.82, 1)
    nt.links.new(noise.outputs['Fac'], rough_ramp.inputs['Fac'])
    nt.links.new(rough_ramp.outputs['Color'], bsdf.inputs['Roughness'])
    bsdf.inputs['Metallic'].default_value = 0.06
    bsdf.inputs['Specular IOR Level'].default_value = 0.55

    # Target image node used by Blender's bake; it is removed before export.
    target = nt.nodes.new('ShaderNodeTexImage')
    target.name = 'BAKE_TARGET'
    target.image = images['base']
    target.select = True
    nt.nodes.active = target
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    return mat, nt, bsdf, target


def bake(obj, target, image, kind: str, high=None):
    target.image = image
    for n in obj.material_slots[0].material.node_tree.nodes:
        n.select = n == target
    obj.material_slots[0].material.node_tree.nodes.active = target
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    scene = bpy.context.scene
    bake_settings = scene.render.bake
    bake_settings.margin = 16
    bake_settings.use_clear = True
    if kind == 'NORMAL' and high is not None:
        high.select_set(True)
        bake_settings.use_selected_to_active = True
        bake_settings.cage_extrusion = 0.02
        bake_settings.max_ray_distance = 0.0
        scene.cycles.samples = 1
        bpy.ops.object.bake(type='NORMAL', normal_space='TANGENT', margin=16, use_clear=True)
        bake_settings.use_selected_to_active = False
        return
    bake_settings.use_selected_to_active = False
    if kind == 'AO':
        scene.cycles.samples = 8
        bpy.ops.object.bake(type='AO', margin=16, use_clear=True)
    elif kind == 'ROUGHNESS':
        scene.cycles.samples = 1
        bpy.ops.object.bake(type='ROUGHNESS', margin=16, use_clear=True)
    else:
        scene.cycles.samples = 1
        bpy.ops.object.bake(type='DIFFUSE', pass_filter={'COLOR'}, margin=16, use_clear=True)


def save_image(img, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    img.filepath_raw = str(path)
    img.file_format = 'JPEG' if path.suffix.lower() in ('.jpg', '.jpeg') else 'PNG'
    img.save()
    return {'path': path.relative_to(ROOT).as_posix(), 'sha256': sha(path), 'size': list(img.size)}


def final_material(obj, maps: dict[str, dict], images: dict[str, object]):
    mat = bpy.data.materials.new('GameBakedPBR')
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new('ShaderNodeOutputMaterial')
    bsdf = nt.nodes.new('ShaderNodeBsdfPrincipled')
    nt.links.new(bsdf.outputs['BSDF'], out.inputs['Surface'])

    def tex(name, non_color=False):
        node = nt.nodes.new('ShaderNodeTexImage')
        node.image = images[name]
        node.interpolation = 'Linear'
        if non_color:
            node.image.colorspace_settings.name = 'Non-Color'
        return node

    base = tex('base')
    nt.links.new(base.outputs['Color'], bsdf.inputs['Base Color'])
    rough = tex('roughness', True)
    nt.links.new(rough.outputs['Color'], bsdf.inputs['Roughness'])
    normal = tex('normal', True)
    nm = nt.nodes.new('ShaderNodeNormalMap')
    nm.inputs['Strength'].default_value = 0.75
    nt.links.new(normal.outputs['Color'], nm.inputs['Color'])
    nt.links.new(nm.outputs['Normal'], bsdf.inputs['Normal'])
    bsdf.inputs['Metallic'].default_value = 0.06

    ao = tex('ao', True)
    group = bpy.data.node_groups.new('glTF Material Output', 'ShaderNodeTree')
    group.interface.new_socket(name='Occlusion', in_out='INPUT', socket_type='NodeSocketFloat')
    group_node = nt.nodes.new('ShaderNodeGroup')
    group_node.node_tree = group
    nt.links.new(ao.outputs['Color'], group_node.inputs['Occlusion'])

    obj.data.materials.clear()
    obj.data.materials.append(mat)
    return mat


def main():
    (low, high, concept, out, maps_dir, report_path), sizes = args()
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(low))
    meshes = [o for o in bpy.context.scene.objects if o.type == 'MESH']
    if not meshes:
        raise SystemExit('no mesh')
    obj = meshes[0]
    for other in meshes[1:]:
        other.select_set(True)
    if len(meshes) > 1:
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.join()
        obj = bpy.context.view_layer.objects.active
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    me = obj.data
    old_uv = me.uv_layers.active
    if old_uv is None:
        old_uv = me.uv_layers.new(name='UVMap')
    if 'FrontUV' in me.uv_layers:
        front_uv = me.uv_layers['FrontUV']
    else:
        front_uv = me.uv_layers.new(name='FrontUV')
    for loop in me.loops:
        front_uv.data[loop.index].uv = old_uv.data[loop.index].uv
    me.uv_layers.active = old_uv
    def uv_candidate(angle: float, average: bool, margin: float, shape: str | None,
                     island_margin: float = 0.006):
        bpy.ops.object.mode_set(mode='OBJECT')
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.uv.smart_project(
            angle_limit=math.radians(angle), island_margin=island_margin,
            area_weight=0.0, correct_aspect=True, scale_to_bounds=True,
        )
        if average:
            bpy.ops.uv.select_all(action='SELECT')
            bpy.ops.uv.average_islands_scale()
        if shape:
            bpy.ops.uv.pack_islands(rotate=True, margin=margin, scale=True, shape_method=shape)
        else:
            bpy.ops.uv.pack_islands(rotate=True, margin=margin)
        bpy.ops.object.mode_set(mode='OBJECT')
        return uv_coverage(obj)

    # Try the known-good packing families and keep the best footprint. The
    # averaged variants equalise texel density; sparse bar/lattice meshes can
    # pack better without averaging, so record which family was chosen.
    candidates = {
        'baseline_66': uv_candidate(66, False, 0.002, None),
        'average_66': uv_candidate(66, True, 0.001, 'CONCAVE'),
        'baseline_89': uv_candidate(89, False, 0.002, None),
        'average_89': uv_candidate(89, True, 0.001, 'CONCAVE'),
        'dense_pack_66': uv_candidate(66, False, 0.0005, None, island_margin=0.004),
        'dense_pack_66_p001': uv_candidate(66, False, 0.001, None, island_margin=0.003),
    }
    best_name = max(candidates, key=candidates.get)
    selected_angle = 89 if '89' in best_name else 66
    selected_average = best_name.startswith('average')
    selected_margin = 0.001 if selected_average else 0.002
    if best_name == 'dense_pack_66':
        selected_margin = 0.0005
    elif best_name == 'dense_pack_66_p001':
        selected_margin = 0.001
    selected_island_margin = 0.004 if best_name == 'dense_pack_66' else (0.003 if best_name == 'dense_pack_66_p001' else 0.006)
    # Re-run the selected candidate so the active UVs match the recorded choice.
    coverage = uv_candidate(selected_angle, selected_average, selected_margin,
                            'CONCAVE' if selected_average else None,
                            island_margin=selected_island_margin)
    me.uv_layers.active = me.uv_layers.get('UVMap') or me.uv_layers[-1]
    surface = surface_area(obj)
    texel_density = math.sqrt(coverage * sizes['base'] ** 2 / max(surface, 1e-9))

    maps_dir.mkdir(parents=True, exist_ok=True)
    images = {}
    map_rows = {}
    for name in ('base', 'ao', 'normal', 'roughness'):
        images[name] = make_image(name, sizes[name])
    mat, nt, bsdf, target = make_material(obj, concept, images)

    bpy.context.scene.render.engine = 'CYCLES'
    bpy.context.scene.cycles.device = 'CPU'
    bpy.context.scene.cycles.use_denoising = False
    if bpy.context.scene.world is None:
        bpy.context.scene.world = bpy.data.worlds.new('BakeWorld')
    bpy.context.scene.world.color = (1, 1, 1)

    high_obj = None
    if high.is_file():
        bpy.ops.import_scene.gltf(filepath=str(high))
        high_obj = [o for o in bpy.context.scene.objects if o.type == 'MESH' and o != obj][-1]
        high_obj.hide_render = False
    bake(obj, target, images['base'], 'DIFFUSE')
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bake(obj, target, images['ao'], 'AO')
    bake(obj, target, images['roughness'], 'ROUGHNESS')
    if high_obj:
        bake(obj, target, images['normal'], 'NORMAL', high_obj)
        bpy.ops.object.select_all(action='DESELECT')
        high_obj.select_set(True)
        bpy.context.view_layer.objects.active = high_obj
        bpy.ops.object.delete()
    else:
        bake(obj, target, images['normal'], 'NORMAL')

    for name, img in images.items():
        map_rows[name] = save_image(img, maps_dir / (f'{name}.jpg' if name != 'normal' else f'{name}.png'))

    # Keep exactly one real game UV set; FrontUV was only the bake donor.
    me.uv_layers.active = me.uv_layers['UVMap']
    if 'FrontUV' in me.uv_layers:
        me.uv_layers.remove(me.uv_layers['FrontUV'])
    final_material(obj, map_rows, images)
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    out.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=str(out), export_format='GLB', use_selection=True,
        export_yup=True, export_materials='EXPORT', export_animations=True,
        export_morph=True, export_image_format='AUTO', export_apply=False,
    )
    doc = {
        'source': str(low), 'source_sha256': sha(low),
        'high': str(high) if high.is_file() else None,
        'high_sha256': sha(high) if high.is_file() else None,
        'concept': str(concept), 'concept_sha256': sha(concept) if concept.is_file() else None,
        'output': str(out), 'output_sha256': sha(out),
        'uv_coverage': round(coverage, 5),
        'uv_candidates': {k: round(v, 5) for k, v in candidates.items()},
        'uv_pack': best_name,
        'uv_island_margin': selected_island_margin,
        'uv_texel_density_equalised': selected_average,
        'surface_area': round(surface, 6),
        'texel_density': round(texel_density, 5),
        'map_sizes': sizes,
        'maps': map_rows,
        'map_set': True,
        'uv_layer': me.uv_layers.active.name,
        'triangles': len(me.loop_triangles),
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(doc, indent=2), encoding='utf-8')
    print('BAKED', json.dumps({k: doc[k] for k in ('uv_coverage', 'output', 'maps')}), flush=True)


if __name__ == '__main__':
    main()
