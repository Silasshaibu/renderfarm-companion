import bpy as b, os, pathlib
from mathutils import Vector
import tempfile
root=pathlib.Path(tempfile.mkdtemp(prefix='renderfarm-probe-'))
print('PATH_TO_PROBE',root)
(root/'assets'/'maps').mkdir(parents=True,exist_ok=True)
def reset():
 b.ops.wm.read_factory_settings(use_empty=True)
def save(name):
 b.ops.wm.save_as_mainfile(filepath=str(root/name),relative_remap=True)
def link(name,ob):
 with b.data.libraries.load(str(root/name),link=True) as (a,d):d.objects=[ob]
 b.context.scene.collection.objects.link(d.objects[0])
 return d.objects[0]
def camera():
 s=b.context.scene
 s.render.engine='CYCLES';s.cycles.samples=4;s.render.resolution_x=320;s.render.resolution_y=240;s.render.resolution_percentage=100
 s.render.image_settings.file_format='PNG';s.render.filepath='//renders/'
 s.frame_start=1;s.frame_end=12
 b.ops.object.camera_add(location=(4,-6,4))
 s.camera=b.context.object;s.camera.rotation_euler=(Vector((0,0,.6))-s.camera.location).to_track_quat('-Z','Y').to_euler()
 b.ops.object.light_add(type='AREA',location=(1,-2,5))
 b.context.object.data.energy=520
reset()
b.ops.mesh.primitive_uv_sphere_add(radius=.8,location=(0,0,0))
o=b.context.object;o.name='Amber'
im=b.data.images.new('AmberMap',width=16,height=16)
im.pixels[:]=[v for i in range(256) for v in ((1,.25,.02,1) if (i//64+i%16//4)%2 else (.1,.4,.8,1))]
im.filepath_raw=str(root/'assets/maps/check.png');im.file_format='PNG';im.save()
m=b.data.materials.new('Checker');m.use_nodes=True
tex=m.node_tree.nodes.new('ShaderNodeTexImage');tex.image=b.data.images.load(im.filepath_raw)
m.node_tree.links.new(tex.outputs[0],m.node_tree.nodes.get('Principled BSDF').inputs[0]);o.data.materials.append(m)
save('assets/prop.blend')
reset()
link('assets/prop.blend','Amber')
save('assets/set.blend')
reset()
camera()
with b.data.libraries.load(str(root/'assets/set.blend'),link=True) as (a,d):d.scenes=[a.scenes[0]]
b.context.scene.background_set=d.scenes[0]
b.ops.mesh.primitive_grid_add(x_subdivisions=14,y_subdivisions=14,size=2.4,location=(0,0,1.65))
o=b.context.object;o.name='Fabric'
g=o.vertex_groups.new(name='Pinned');g.add([v.index for v in o.data.vertices if v.co.y>1.15],1,'REPLACE')
mod=o.modifiers.new('Cloth','CLOTH');mod.settings.vertex_group_mass=g.name
pc=mod.point_cache;pc.frame_start=1;pc.frame_end=12
save('linked.blend')
pc.use_disk_cache=True
with b.context.temp_override(point_cache=pc): b.ops.ptcache.bake(bake=True)
assert pc.is_baked
save('linked.blend')
reset();camera();b.ops.mesh.primitive_cube_add(size=1.4);save('simple.blend')
b.ops.wm.open_mainfile(filepath=str(root/'linked.blend'))
print('LIBRARIES',[(l.name,l.filepath) for l in b.data.libraries])
print('CACHE',b.data.objects['Fabric'].modifiers[0].point_cache.is_baked)
