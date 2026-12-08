# Changelog

## 3.2.0 (2026-12-08)

Changes in this modified version, on top of RBXMonkey 3.1.2 by Cautioned.

### Added
- **Import Animations (.rbxm/.rbxmx)** operator (`object.rbxanims_import_animations`):
  - Button in the Setup panel under *Generate Armature*, plus an entry under *File › Import*.
  - Imports Roblox KeyframeSequences from XML `.rbxmx` and binary `.rbxm` files (LZ4-compressed; zstd-compressed `.rbxm` files aren't supported, so re-save those as `.rbxmx`).
  - Selecting several files at once, or a whole folder with subfolders.
  - One action per animation, with a fake user; the first imported action is set active and the timeline is fitted to it.
  - Options: *Whole Folder*, *Skip Other Rig Types*, *Replace Same-Named Actions*.
- `animation/keyframe_files.py`: a reader for KeyframeSequence files that doesn't depend on Blender.

### Changed
- `server/requests.py`: the body of the live-sync animation import is now a reusable function, `import_animation_data(ao, animation_data, action_name=None, root_relative=False)`. Live-sync behaviour is unchanged.
- File imports use `root_relative=True`: HumanoidRootPart poses are applied on top of the root's rest position, so rigs standing above the world origin no longer drop to it.

### Project
- Added `LICENSE` (GPL-3.0 text), `README.md`, `CHANGELOG.md` and `.gitignore`.
