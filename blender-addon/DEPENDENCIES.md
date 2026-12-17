# Blender Dependency Manager 2.2.0

In Blender open Render Properties → Renderfarm Render Submitter → Renderfarm Job → Dependency Manager. Inspect paths, search by object or type, or show only missing files. This scan runs locally without signing in. Reopen the dialog to refresh. Save the scene before submitting. Both submission paths rescan on the main thread and stop on missing references.

Deploy the matching web API, VM bootstrap and local worker before using the new add-on for real jobs. The separate desktop file picker cannot inspect Blender datablocks. For dependency-aware submission use the Blender add-on. The cloud image must contain the selected Blender binary, including /opt/blender/blender-5-2/blender for 5.2.

The blender-tree-v1 manifest preserves the scene stem and relative folder structure. Use Blender-relative paths in the main file and libraries. Absolute paths across machines or drives are not rewritten. Packed textures remain embedded. The scanner covers library-owned images, sequences, UDIM tiles, disk point caches and selected fluid and geometry node bake formats. It cannot infer arbitrary file paths in scripts or guarantee every simulator's file format. Inspect the list before sending a project.

## Reproduce the regression test

Use Blender 5.2.2 with Python 3. Run from the repository root. The generator writes only into a new temporary directory. Pass its printed folder to the second command.

```shell
blender --background --factory-startup --python-exit-code 1 --python tests/create_dependency_probe.py
blender --background --factory-startup --python-exit-code 1 --python tests/blender_dependencies.py -- PATH_TO_PROBE
```

The test replaces network and storage calls with local fixtures. It verifies one standalone file and 16 linked project files, checks both submission manifests, restores the local worker tree, and removes a texture and cache frame from an isolated copy to test missing-file detection.
