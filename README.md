# Going Commando — Original Proportions

Your own characters as looks for Ratchet, with their original proportions, outfits and textures, faces that blink and speak, and hair that can move. Body sizes can be adjusted per model. Accepts Blender, FBX, glTF and OBJ.

For: Going Commando NTSC-U v2.00 (Greatest Hits). Needs OpenRAC 1.2.0 or newer, on Windows x64.

## Install

In the OpenRAC launcher, open the game's **Mods** tab, then either:

- choose **Add from a link** and paste this page's address, or
- download the `.zip` from the **Releases** page and add it. Do not unzip it.

Then turn the mod on.

The mod comes without any character: you add your own, as `.blend`, `.fbx`, `.glb`, `.gltf` or `.obj`.

Characters keep their shape in the cutscenes too: in the ship between two planets, and where you play Clank and Ratchet is beside him.

A character made with expressions blinks and opens its mouth with Ratchet. Its hair moves when `animate_hair` is `true` in its `.json` file.

## What you need

- [Blender](https://www.blender.org/), installed.
- **Model Swap Framework** by Slim Cognito, installed in Going Commando. It is a separate mod and is not included.

## Add a character

1. Close the game.
2. The first time, open the mod's folder and run `model-import\Import Models.cmd`. It makes the folder `local-model-packs\rac2-auto-import\Models` in your OpenRAC folder.
3. Make a folder in `Models`, and put the model and its pictures in it.
4. Start the game. The import runs by itself; the first one can take a few minutes. Start the game once more if the character is not there.
5. Pick it at the Cosmetics Station.

Each model gets a `.json` file to change its size, its proportions, its clothes and its colours. See `model-import/GUIDE - json file.txt`. The `Reports` folder, beside `Models`, tells how each import went and what to check.

Only use models you are allowed to use, and follow their authors' terms.

## Build

See [PUBLISHING.md](PUBLISHING.md).

## License

GPL-3.0-or-later, see [LICENSE](LICENSE). Work by others is listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

This is a fan project. It is not affiliated with or endorsed by Sony Interactive Entertainment or Insomniac Games. No game files are included.
