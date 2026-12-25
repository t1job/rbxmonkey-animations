# Changelog

## 3.5.0 (2026-12-25)

### Added
- **Import Avatar (Username)** in Setup and *File › Import*: type a Roblox username (or user ID, or profile link) to import that player's avatar already rigged, with its body, colours, face, classic clothing, T-shirt, 3D clothing and accessories. It stands on the ground at the centre of the scene and works with Import Animations straight away.
  - **Rig**: the avatar's own body type, or build it as R6 or R15.
  - **Accessories** can be turned off.
  - The Roblox login is required, because Roblox only gives current heads and faces to signed-in users.
  - Anything that can't be imported is named in the message at the end. Makeup isn't supported, and 3D clothing is left out on R6 (as in Roblox).
- **Import Roblox** shows T-shirts (`ShirtGraphic`) on the torso.

### Fixed
- Characters wearing Roblox's default face were imported with a solid black head.

## 3.4.1 (2026-12-11)

### Changed
- **Import Roblox** Preview on Click now previews places (`.rbxl`/`.rbxlx`) and models over 1,000 parts as a quick block preview: every visible part is shown as a coloured box, with no downloads, in about a second even for large places. The view frames where most of the parts are. Smaller models still preview with their real meshes.
- The panel button is named **Import Roblox (.rbxm/.rbxl)** again (it still opens `.rbxmx`/`.rbxlx`), and so is the *File › Import* entry.

## 3.4.0 (2026-12-11)

### Added
- **Preview on Click** for **Import Rig (.obj)** and **Import Roblox**: clicking a file in the import window shows the rig or model in the viewport and frames the view on it. Clicking another file swaps it; Cancel removes it and puts the view, selection and target rig back; Import replaces it with the real import.
  - Roblox models over 1,000 parts and places (`.rbxl`/`.rbxlx`) aren't previewed, because loading them takes too long for a click; the window says so instead.
  - The weapon target pop-up is skipped while previewing.
- **Import Roblox** reads Roblox XML files, `.rbxmx` models and `.rbxlx` places, as well as binary `.rbxm`/`.rbxl`. XML is detected from the file's contents, so it also works for **Add Weapon** (`.rbxmx`) and for XML assets downloaded during import. Part colours saved as `Color` in XML are converted to match binary files.

## 3.3.0 (2026-12-10)

### Added
- **Preview on Click** in the Import Animations file browser: clicking a file plays its animation on the rig while the window is open. Files made for the other rig type (R15 on R6 or the reverse) show a message instead of a partial preview. Cancelling or importing restores the rig's action, pose, mode, the timeline and playback.
- **Effects** section in the panel (between Setup and Connection) with **Add Blood (.abc)**:
  - Imports a blood-splatter Alembic without changing the frame range and keeps only the blood mesh (option to keep the simulation's helper objects).
  - Keys the cache time (Override Frame) so the splash plays across the rig's current animation, or from the current frame to its end. The cache's start and end are detected automatically or can be set by hand. The blood is hidden before it starts.
  - Follows the rig with a Copy Location constraint (Torso / UpperTorso / HumanoidRootPart, or a chosen bone; rotation optional), with a scale option.
  - Appends the blood material (default `blood mat`) from a .blend next to the .abc or a chosen one.
  - Puts the blood in a `RBXMonkey Effects` collection. The .abc and material paths are remembered in the add-on preferences.
- **Effects › Add Weapon**: imports a weapon and holds it in the rig's right hand (`Right Arm` on R6, `RightHand` on R15, or a chosen bone).
  - Formats: `.obj`, `.fbx`, `.gltf`/`.glb`, `.stl`, `.ply`, `.usd`/`.usda`/`.usdc`/`.usdz`, `.abc`, `.x3d`/`.wrl`, and Roblox `.rbxm` (MeshParts are downloaded, so the Roblox login is needed; invisible parts and the import's rig scaffolding are removed).
  - Grip: a `.rbxm` weapon's `_grip`/grip attachment, `RightGripAttachment`, or Tool `Handle` + `Grip` is lined up with the hand. Other files are aimed along their longest axis with the muzzle at the slimmer end, or along a chosen axis.
  - The weapon is grouped under a `Weapon_<name>` empty with a Child Of constraint on the hand bone; move, rotate or scale that empty to adjust the hold.
  - Extra scenes that some glTF/USD files bring in are discarded.

### Changed
- **Import Animations** no longer changes the scene's frame range or current frame; the timeline stays as you set it, as the frame rate already did. Imported actions still start at frame 0.
- File imports replace only the rig's active action; NLA tracks and drivers on the armature are kept.

### Fixed
- `.rbxm` models saved by current Roblox Studio import their MeshParts: `MeshPart.MeshContent` and `TextureContent` are read when the older `MeshId` / `TextureID` are missing (these parts were skipped as "no mesh" before).
- The version shown in the RBXMonkey panel is read from `blender_manifest.toml`, which is now at 3.3.0. Installs built from the release zip show the correct version.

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
