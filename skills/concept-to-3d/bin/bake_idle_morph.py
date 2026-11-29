"""Bake a subtle looping Idle morph into a prepared game GLB.

Use this when a prepared prop should breathe in the scene but does not need a
skeleton. It adds one shape key and a 2 s action, preserves the prepared
front-planar UV/texture, and re-exports the GLB with animation data.

    blender -b --factory-startup --python-exit-code 1 \
      -P <skill>/bin/bake_idle_morph.py -- in.glb out.glb

The input must be a single-mesh prepared game GLB. The output prints an
ANIMATED JSON receipt with the animation names, morph count and frame range.
"""
import json
import os
import struct
import sys

import bpy


def main():
    argv = sys.argv[sys.argv.index('--') + 1:]
    source, output = (os.path.abspath(p) for p in argv[:2])
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=source)
    meshes = [o for o in bpy.context.scene.objects if o.type == 'MESH']
    if len(meshes) != 1:
        raise SystemExit(f'expected one mesh, got {len(meshes)}')
    obj = meshes[0]

    zs = [v.co.z for v in obj.data.vertices]
    zmin, zmax = min(zs), max(zs)
    height = max(zmax - zmin, 1e-6)

    if obj.data.shape_keys and 'Idle' in obj.data.shape_keys.key_blocks:
        raise SystemExit('mesh already has an Idle shape key; choose a static donor or edit the existing clip')
    if obj.data.shape_keys:
        basis = obj.data.shape_keys.key_blocks.get('Basis')
    else:
        basis = obj.shape_key_add(name='Basis')
    if basis is None:
        raise SystemExit('could not create Basis shape key')

    idle = obj.shape_key_add(name='Idle')
    for point in idle.data:
        x, y, z = point.co
        t = (z - zmin) / height
        # Breathing across the body, a tiny top lean, and a soft squash around
        # the floor pivot. Deliberately small: a living statue, not locomotion.
        point.co.x = x * (1.0 + 0.014 * (1.0 - t)) + 0.010 * t * t
        point.co.y = y * (1.0 + 0.010 * (1.0 - t)) - 0.004 * t * t
        point.co.z = zmin + (z - zmin) * (1.0 + 0.008 * (1.0 - t))

    key = obj.data.shape_keys.key_blocks['Idle']
    for frame, value in ((1, 0.0), (13, 0.52), (25, 1.0), (37, 0.38), (49, 0.0)):
        key.value = value
        key.keyframe_insert(data_path='value', frame=frame)

    scene = bpy.context.scene
    scene.frame_start = 1
    scene.frame_end = 49
    if obj.data.shape_keys.animation_data and obj.data.shape_keys.animation_data.action:
        obj.data.shape_keys.animation_data.action.name = 'Idle'

    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    os.makedirs(os.path.dirname(output), exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=output,
        export_format='GLB',
        use_selection=True,
        export_apply=False,
        export_animations=True,
        export_frame_range=True,
        export_force_sampling=True,
        export_morph=True,
        export_yup=True,
    )

    data = open(output, 'rb').read()
    off, doc = 12, None
    while off + 8 <= len(data):
        length, kind = struct.unpack_from('<II', data, off)
        if kind == 0x4E4F534A:
            doc = json.loads(data[off + 8:off + 8 + length].decode('utf-8').rstrip(' \\0'))
            break
        off += 8 + length
    print('ANIMATED', json.dumps({
        'source': source,
        'output': output,
        'bytes': len(data),
        'animations': [a.get('name') for a in (doc or {}).get('animations', [])],
        'morphTargets': len(obj.data.shape_keys.key_blocks) - 1,
        'frames': [scene.frame_start, scene.frame_end],
    }))


if __name__ == '__main__':
    main()
