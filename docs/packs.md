# Packs: the whole stick in one file

Like MediCat's download, a pack is one file with every tool in it, ready to
extract onto a stick. It's made from your cache, so it includes your
bring-your-own tools and the Ventoy installer, and a new stick needs no internet:

```fish
./helix fetch                                 # bring everything up to date
./helix pack                                  # → helix-boot-<version>-<date>.zip
./install.sh --from helix-boot-<version>-<date>.zip # new stick
./refresh.sh --from helix-boot-<version>-<date>.zip # update a stick
```

`./helix pack --public` makes a pack you can share. It leaves personal files
and tools marked `redistribute = false` in `tools.toml` out of the archive.
Install or update online to get those tools from their publishers.
`--split` also cuts a pack into 2 GiB pieces in a folder
beside it, with a checksum and a script that joins them, checks the result and
starts the installer: for uploading or sending one.

## The friends pack

`./helix pack --friends` makes a pack with tools set up the way the project
ships them, for sharing with people I choose. It keeps the enabled
bring-your-own tools and Lazarus PE. It leaves out the switched-off list,
settings, splash and own icon packs. A tool whose files sit outside the
folder is left out, with a warning. The pack's metadata says
`"friends": true` and the file is named
`helix-boot-<version>-<date>-friends.zip`. `--friends` and `--public` can't be
combined.

The apps can get one from the private part of the Files site, behind a user name
and password (none is published there now):

```sh
./HelixBoot.sh online-pack --friends                  # download the pack
./HelixBoot.sh online-pack --friends --base Old.zip   # update an older one
./HelixBoot.sh online-pack --forget-sign-in           # drop the saved sign-in
```

The sign-in is remembered in `~/.config/helix-boot/friends.json` (mode 0600;
on Windows `%APPDATA%\HelixBoot\friends.json`), and asked for again if the
site rejects it. On Linux the command line asks in the terminal;
`HelixBoot.exe --friends-pack` on Windows asks in a dialog. An interrupted
download resumes. Given an older pack,
only the changed files are downloaded.

The pack carries its own installer, so on another Linux PC the zip is all you need:

```fish
unzip helix-boot-<version>-<date>.zip 'installer/*'   # a few MB
installer/install.sh                               # finds the zip beside it
```

On Windows, take `installer\HelixBoot.exe` out of the zip, keep it next to the
zip and run it: the window picks the pack up on its own (**Tools from: a pack**),
and Install or Update copy everything from it, Ventoy included, with no
downloads. A pack holds both Ventoy packages (Linux and Windows) and the
latest released `HelixBoot.exe`, each checked against its published checksum.

Inside is the stick exactly as `helix sync` lays it out, with boot images
stored uncompressed and each one's sha256 recorded: the boot images, the apps,
every theme preset and your own icons and splash. Extracting
streams files straight onto the stick and checks every image, so a damaged pack
is caught, not booted. A stick filled from a pack refreshes normally
afterwards, keeps the look it had, and keeps tools the pack doesn't have
([why](engine.md#updating-from-more-than-one-pc)).

## Update an existing ZIP

In the Windows and Linux apps, select **Get latest pack** and choose your
starting ZIP. In the Linux terminal, run:

```sh
./HelixBoot.sh online-pack --base Helix.zip
```

The installer prepares a verified public pack in its cache. With no supported
starting pack it can download the whole public ZIP when the Files page offers
one. A local pack selected for offline use needs no network access.

Download `update-pack.py` from the [Files page](https://helixtech.app/files/).
Keep your original pack and run the updater beside it with Python 3.11 or later.

```sh
python3 update-pack.py apply Helix.zip
```

On Windows use `py -3` in place of `python3`. The script can read the original
`Helix.zip` wrapper or the joined pack. It downloads the update for your
starting pack, verifies the files by SHA-256, and writes a new ZIP locally.
Keep enough space for the new ZIP alongside the original.

For a full update with your own Lazarus PE and BYO files, use the supplied full
update ZIP and point at an authorized copy of its media folder.

```sh
python3 update-pack.py apply Helix.zip --update full-update.zip --media-dir ./media
```

The media folder uses `pe/out/LazarusPE.iso` and `byo/` paths. The updater
verifies these images by SHA-256 and reuses identical files already in the
starting pack.

> [!IMPORTANT]
> A personal pack holds your licensed tools, so keep it private: a drive, a NAS or your
> own cloud storage, never a public repo or release. Packs made in this folder
> are git-ignored.
