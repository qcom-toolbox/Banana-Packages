# Banana OS packages

The official package repository of [Banana OS](https://github.com/qcom-toolbox/Banana-OS).
Apps get their new versions here without waiting for a new version of the system.

- **In Banana OS** (build 612 or newer, 64-bit) nothing has to be set up: the App Store
  shows these packages, and `apt update` then `apt install NAME` installs one.
- **The list**: <https://qcom-toolbox.github.io/Banana-Packages/>

An older system has to be updated first (*Settings > Update*, or `update`). The list says
which build each package needs; a system that is too old for one says so.

## How a package gets here

`packages/NAME.toml` says where a package comes from: a file of a GitHub release, or
an app of Banana OS's newest image. Twice a day, and when a file here changes, the
[workflow](.github/workflows/publish.yml):

1. looks for versions newer than the published ones, and checks the package;
2. starts Banana OS in QEMU - the oldest build the package is for, and the newest -,
   installs it there with `apt install`, runs its tests and removes it again;
3. publishes it as a [release](../../releases), adds its record to `published/`,
   signs the list and puts it online;
4. installs from the real repository once more, as everybody does.

When a step fails, nothing is published. [`tools/packages.py`](tools/packages.py)
describes the `.toml` files; on a PC:

```sh
git clone --depth 1 https://github.com/qcom-toolbox/Banana-OS os
python3 tools/packages.py plan NAME --keep-version      # out/pool/NAME_VERSION.bpk
python3 tools/packages.py stage http://10.0.2.2:8123
python3 tools/test_vm.py Banana_OS.iso
```

## Signatures

The list carries the SHA-256 of every package and is signed with Ed25519. Banana OS has
the two public keys in [`KEYS`](KEYS), takes a list signed by either, and refuses one that
is older than the last it saw. The workflow signs with the first key. The second is kept
offline: if the first is ever lost, the repository goes on with it.

## Licences

The recipes and tools here: GPL-3.0-or-later. Each package has its own licence, in the
package; its release says where its source code is.

The Minecraft launcher is not made by, nor connected with, Mojang or Microsoft.
