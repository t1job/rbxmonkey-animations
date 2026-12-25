# RBXMonkey – Roblox Importer/Exporter for Blender (with animation file import)

A modified version of **RBXMonkey** by **Cautioned**, a Blender add-on for moving rigs and animations between Roblox Studio and Blender.

This version adds an **Import Animations** button. It loads Roblox animations saved as `.rbxm` / `.rbxmx` files (KeyframeSequences) straight onto a rig built with **Generate Armature**. Studio doesn't need to be running.

## What's new in this version

- **Import Animations (.rbxm/.rbxmx)** button in the *Setup* box, under *Generate Armature*. It's also under **File › Import › Roblox Animations (.rbxm/.rbxmx)**.
- Works with **R6, R15 and custom Motor6D rigs**. Bones are matched to the animation's poses by part name.
- Reads both XML (`.rbxmx`) and binary (`.rbxm`) files, including files that hold many animations.
- Each animation becomes its **own action**, named after the animation and saved with a fake user. Switch between them in **Dope Sheet › Action Editor**.
- Import options:
  - **Whole Folder**: import every `.rbxm`/`.rbxmx` in a folder and its subfolders.
  - **Skip Other Rig Types**: skip animations that don't fit the rig (for example R15 animations on an R6 rig).
  - **Replace Same-Named Actions**: re-importing replaces the action instead of adding a `.001` copy.
- Uses the same pose maths as RBXMonkey's live-sync importer, including Roblox easing styles and IK rig handling. The rig stays where it stands: HumanoidRootPart motion is applied relative to its rest position.
- **Preview on Click**: in the import window, clicking a file plays it on the rig before you import. **Import Rig** and **Import Roblox** do the same for models: clicking a file shows it in the viewport first.
- **Import Avatar (Username)**: type a Roblox username to import that player's avatar, rigged as R6 or R15 and ready to animate. Needs the Roblox login.
- **Roblox XML files**: **Import Roblox** opens `.rbxmx` models and `.rbxlx` places as well as `.rbxm`/`.rbxl`.
- **Effects › Add Blood (.abc)**: adds a blood-splatter Alembic timed to the rig's current animation and following the rig. Bring your own `.abc` and material `.blend`; none are included with this add-on.
- **Effects › Add Weapon**: imports a weapon (`.obj`, `.fbx`, `.gltf`/`.glb`, `.stl`, `.ply`, `.usd`, `.abc` or Roblox `.rbxm`) and constrains it to the rig's right hand. Grip attachments in `.rbxm` weapons are used when present; adjust the hold by moving the `Weapon_<name>` empty.

See [CHANGELOG.md](CHANGELOG.md) for details.

## Requirements

- Blender **4.2 or newer** (tested on Blender 5.3).

## Installing

1. Download the `.zip` from this repository's **Releases** page. Don't unzip it.
2. In Blender, open **Edit › Preferences › Get Extensions**, open the **⌄** menu at the top right, and choose **Install from Disk…**.
3. Pick the zip. The **RBXMonkey** tab appears in the 3D Viewport sidebar (press **N**).

If the official RBXMonkey is already installed, disable or remove it first. Both use the same extension id, so only one can be active.

## Importing animations

1. Bring your rig in with **Import Rig (.obj)** or **Import Roblox (.rbxm/.rbxl)**, then press **Generate Armature**. Or use **Import Avatar (Username)**, which generates the armature for you.
2. In **Armature Operations**, set **Target** to that armature.
3. Press **Import Animations (.rbxm/.rbxmx)**, select one or more files (or tick **Whole Folder**), and press import.
4. Switch animations in **Dope Sheet › Action Editor**.

Animations are sampled at the scene's frame rate. Keyframes that fall between frames are kept.

## Credits and licence

- Original add-on: **RBXMonkey** © 2025 Cautioned.
- This version adds animation file import on top of RBXMonkey 3.1.2.

This program is free software: you can redistribute it and/or modify it under the terms of the **GNU General Public License, version 3 or (at your option) any later version**. See [LICENSE](LICENSE). It comes with no warranty.

This is not an official RBXMonkey release, and it isn't affiliated with or endorsed by Roblox Corporation.
