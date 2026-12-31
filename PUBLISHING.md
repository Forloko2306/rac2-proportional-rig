# Build and publish

## Put it on GitHub the first time

1. On github.com, choose **New repository**.
   - Name: `rac2-proportional-rig`
   - Description: Import your own characters in Going Commando with their own proportions, for OpenRAC.
   - Choose **Public**. Do not add a README, a license or a .gitignore: they are already here.
2. On the new page, choose **uploading an existing file**.
3. Drag everything inside the `repository` folder there, folders included, then choose **Commit changes**.
4. Choose **Releases**, then **Create a new release**.
5. In **Choose a tag**, type `v1.3.14` and create it.
6. Drag the two files of the `release` folder there: `rac2-proportional-rig-1.3.14-windows-x86_64.zip` and `SHA256SUMS`. Then choose **Publish release**.

Do the release last: the launcher reads the files as they were when the tag was made.

Players can now paste the repository's address in the OpenRAC launcher.

## Update the mod

1. Change its code, and raise the version both in `openrac-mod.json` and in `proportional-rig.cpp`.
2. Build and package, as below.
3. Upload the changed files first. Then make a new release, with a new tag, the new `.zip` and the new `SHA256SUMS`.

## Build

You need [Zig](https://ziglang.org/download/) and the OpenRAC mod SDK 1.42.

```powershell
.\build.ps1 -Zig C:\path\to\zig.exe -Sdk C:\path\to\openrac-mod-sdk-1.42.0
```

## Package

```powershell
python tools\package.py
```

It writes the `.zip` and `SHA256SUMS` in `dist`.

## Never publish

- Files made by **Prepare Game Files.cmd**: they come from the games.
- Models, pictures or sounds taken from the games, and models made by other people.
