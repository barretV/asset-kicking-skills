"""Replace the embedded concept texture in a prepared game GLB.

Variant models should reuse the approved geometry and animation instead of
paying for a new image-to-3D pass. This imports the prepared GLB, swaps every
embedded image for the new painted texture, and re-exports with animation data.

    blender -b --factory-startup --python-exit-code 1 \
      -P <skill>/bin/reskin_game_glb.py -- in.glb texture.png out.glb

The input texture should already be opaque and edge-bled if the mesh uses the
front-planar UV contract. The output prints a RESKINNED JSON receipt with image,
animation and material counts so the caller can verify the export.
"""
import json
import os
import struct
import sys

import bpy


def main():
    argv = sys.argv[sys.argv.index('--') + 1:]
    source, texture, output = (os.path.abspath(p) for p in argv[:3])
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=source)

    replaced = 0
    for image in bpy.data.images:
        if image.size[0] == 0 or image.size[1] == 0:
            continue
        image.filepath = texture
        image.source = 'FILE'
        image.reload()
        replaced += 1
    if not replaced:
        raise SystemExit('no embedded images found to reskin')

    os.makedirs(os.path.dirname(output), exist_ok=True)
    bpy.ops.object.select_all(action='DESELECT')
    for obj in bpy.context.scene.objects:
        obj.select_set(True)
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
    print('RESKINNED', json.dumps({
        'source': source,
        'texture': texture,
        'output': output,
        'bytes': len(data),
        'images': len((doc or {}).get('images', [])),
        'animations': [a.get('name') for a in (doc or {}).get('animations', [])],
        'materials': [m.get('name') for m in (doc or {}).get('materials', [])],
    }))


if __name__ == '__main__':
    main()
