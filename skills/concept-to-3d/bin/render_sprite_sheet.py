"""Render a game-ready animated sprite sheet from a prepared GLB.

The clip is authored procedurally on the imported object and rendered from one
fixed orthographic front camera with a transparent film. Frames are saved as
individual RGBA PNGs; `build_sprite_sheet.py` assembles the atlas, adds the
project's dark outline and writes timing metadata.

    blender -b --factory-startup --python-exit-code 1 \
      -P bin/render_sprite_sheet.py -- sigil.glb frames/ \
      --frames 8 --fps 12 --anim glitch --size 128 --view front

Frame 0 is the start of the loop. `glitch` is a deliberately tiny two-axis
jitter plus a breath scale, so the silhouette remains readable at HUD size.
The prepared GLB's painted front is +Z; `--view front` puts the camera on -Y.
"""
import argparse
import json
import math
import os
import sys
from pathlib import Path

import bpy
from mathutils import Vector


def find_image(mat):
    if not mat or not mat.use_nodes:
        return None
    for node in mat.node_tree.nodes:
        if node.type == 'TEX_IMAGE' and node.image:
            return node.image
    return None


def flat_material(mat):
    """Use the baked concept as emission so the render is deterministic."""
    image = find_image(mat)
    if image is None:
        return
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new('ShaderNodeOutputMaterial')
    tex = nt.nodes.new('ShaderNodeTexImage')
    tex.image = image
    tex.interpolation = 'Linear'
    emission = nt.nodes.new('ShaderNodeEmission')
    emission.inputs['Strength'].default_value = 1.0
    nt.links.new(tex.outputs['Color'], emission.inputs['Color'])
    nt.links.new(emission.outputs['Emission'], out.inputs['Surface'])


def main():
    argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument('glb')
    ap.add_argument('frames_dir')
    ap.add_argument('--frames', type=int, default=8)
    ap.add_argument('--fps', type=float, default=12)
    ap.add_argument('--anim', choices=('glitch', 'idle', 'none'), default='glitch')
    ap.add_argument('--size', type=int, default=128)
    ap.add_argument('--view', choices=('front', 'back'), default='front')
    ap.add_argument('--out-json')
    args = ap.parse_args(argv)

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=os.path.abspath(args.glb))
    meshes = [o for o in bpy.context.scene.objects if o.type == 'MESH']
    if not meshes:
        raise SystemExit('no mesh in GLB')
    obj = meshes[0]
    for m in meshes:
        for mat in m.data.materials:
            flat_material(mat)

    # Body bounds from the evaluated vertices (the GLB import is already in
    # Blender's Z-up frame, ready for an orthographic front camera).
    pts = [obj.matrix_world @ v.co for v in obj.data.vertices]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    center = (lo + hi) * 0.5
    span = max(hi.x - lo.x, hi.z - lo.z, 1e-4)

    scene = bpy.context.scene
    scene.render.engine = 'BLENDER_EEVEE_NEXT' if 'BLENDER_EEVEE_NEXT' in {
        e.identifier for e in bpy.types.RenderSettings.bl_rna.properties['engine'].enum_items
    } else 'BLENDER_EEVEE'
    scene.render.resolution_x = args.size
    scene.render.resolution_y = args.size
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = 'PNG'
    scene.render.image_settings.color_mode = 'RGBA'
    scene.render.image_settings.color_depth = '8'
    scene.view_settings.view_transform = 'Standard'
    scene.view_settings.look = 'None'
    scene.view_settings.exposure = 0
    scene.view_settings.gamma = 1
    if hasattr(scene, 'eevee'):
        scene.eevee.taa_render_samples = 32

    cam_data = bpy.data.cameras.new('SheetCamera')
    cam_data.type = 'ORTHO'
    cam_data.ortho_scale = span * 1.24
    cam_data.clip_end = span * 20
    cam = bpy.data.objects.new('SheetCamera', cam_data)
    scene.collection.objects.link(cam)
    scene.camera = cam
    direction = -1 if args.view == 'front' else 1
    cam.location = (center.x, center.y + direction * span * 3.0, center.z)
    cam.rotation_euler = (center - cam.location).normalized().to_track_quat('-Z', 'Y').to_euler()

    # Keep the object's imported transform as the baseline.
    base_loc = obj.location.copy()
    base_rot = obj.rotation_euler.copy()
    base_scale = obj.scale.copy()
    out_dir = Path(args.frames_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    frame_files = []
    for i in range(args.frames):
        t = i / args.frames
        # The clip is a loop. These are authored transforms, not generated
        # random offsets, so a repeat render is deterministic.
        if args.anim == 'glitch':
            phase = t * math.tau
            obj.location = base_loc + Vector((
                math.sin(phase * 2.0) * span * 0.006,
                0.0,
                math.sin(phase * 3.0) * span * 0.003,
            ))
            obj.rotation_euler = (
                base_rot.x,
                base_rot.y,
                base_rot.z + math.sin(phase) * 0.016,
            )
            obj.scale = base_scale * (1.0 + math.sin(phase * 2.0) * 0.008)
        elif args.anim == 'idle':
            phase = t * math.tau
            obj.location = base_loc + Vector((0.0, 0.0, math.sin(phase) * span * 0.012))
            obj.scale = base_scale * (1.0 + math.sin(phase) * 0.006)
        else:
            obj.location = base_loc
            obj.rotation_euler = base_rot
            obj.scale = base_scale
        scene.frame_set(1)
        bpy.context.view_layer.update()
        path = out_dir / f'frame-{i:02d}.png'
        scene.render.filepath = os.path.abspath(path)
        bpy.ops.render.render(write_still=True)
        frame_files.append(str(path))
        print('FRAME', i, path, flush=True)

    meta = {
        'source': os.path.abspath(args.glb),
        'view': args.view,
        'frames': args.frames,
        'fps': args.fps,
        'duration': args.frames / args.fps,
        'size': [args.size, args.size],
        'animation': args.anim,
        'frame_files': frame_files,
    }
    if args.out_json:
        os.makedirs(os.path.dirname(os.path.abspath(args.out_json)), exist_ok=True)
        with open(args.out_json, 'w', encoding='utf-8') as fh:
            json.dump(meta, fh, indent=2)
    print('RENDERED', json.dumps(meta))


if __name__ == '__main__':
    main()
