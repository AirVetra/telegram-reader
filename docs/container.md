# Telegram Reader in a container or on a NAS

This guide is for a Debian or Ubuntu container, for example on a NAS. Such a computer has no
desktop, so a start script runs GNOME Keyring itself. The sign-in survives a container that is
made again, because it is kept on a volume.

This way has less protection than a desktop. The password of the keyring is in a file with mode
600 on the volume. The mode protects it from other users of the computer. It does not protect it
from a person or a program that can read the volume, runs as the same user, or can run `docker`
on the host. They can read the password and the keyring, use your Telegram account and change the
list of excluded chats with `docker exec`. That includes the administrator of the NAS, a backup
of the volume, and Claude Code, in the container or on the host. If a volume or a backup is lost,
end the session in Telegram → Settings → Devices.

## What you need

- Docker (Container Station on a QNAP), or a Debian or Ubuntu system of your own.
- A 64-bit system.
- Your API ID and API hash from <https://my.telegram.org>.
- The Telegram app on your phone, to scan a QR code.

## 1. Build the image

The [Dockerfile](container/Dockerfile) installs the packages (`dbus`, `gnome-keyring`,
`ca-certificates`, `tini`), [uv](https://docs.astral.sh/uv/) and the reader, and adds the
[start script](container/tg-reader-container.sh). In a copy of the repository, run:

```
docker build -t telegram-reader docs/container
```

With only these two files, put them into one folder and run `docker build -t telegram-reader .`
there.

Do not install the packages by hand in a running container. They are gone when the container is
made again, and then Claude Code starts before the reader can run.

The image holds no secret. The version of the reader is pinned; for another one add
`--build-arg READER_VERSION=<version>`.

## 2. Start the container

```
docker run -d --name telegram-reader --restart unless-stopped \
  -v telegram-reader-home:/home/reader telegram-reader
```

Everything to keep is on the volume at `/home/reader`:

| Folder | Holds |
|---|---|
| `.telegram-reader/.kp` | the password of the keyring |
| `.telegram-reader/data/` | the keyring with the sign-in, and the speech model |
| `.telegram-reader/lists/` | `excluded-chats.txt`, `opened-chats.txt`, `known-chats.json` |
| `.local/state/tg-reader/` | the call log |

Use a named volume, as above. A shared folder of the NAS is a risk: the user with number 1000 on
the NAS can be a real person, who then reads the password and the keyring. Some shared folders
ignore file modes or take no hard links, and the script stops at a folder that another user owns.

## 3. Make the lists

The reader reads nothing until both list files exist. Empty files mean "no chat is excluded".
What to write in them is in the [README](../README.md).

```
docker exec telegram-reader sh -c 'umask 077; mkdir -p ~/.telegram-reader/lists &&
  cd ~/.telegram-reader/lists && touch excluded-chats.txt opened-chats.txt'
```

The web console of the container itself has no `docker`. There, in steps 3 and 4, run only the
part that follows the container name: `tg-reader-container login`, and for the lists
`mkdir -p ~/.telegram-reader/lists && cd ~/.telegram-reader/lists && touch excluded-chats.txt opened-chats.txt`.

## 4. Sign in

Run this in a terminal of your own, or in the web console of the NAS. Do not ask Claude to run
it.

```
docker exec -it telegram-reader tg-reader-container login
```

It asks for the API ID and API hash and then draws a QR code. Scan it in the Telegram app:
Settings → Devices → Link Desktop Device. Never show the code to anyone else. The code needs a
window of at least 37 columns and 20 lines. If the window is smaller, `login` says so and draws
nothing. If the phone cannot read the code, use `login --code`.

Use the start script for every command. Where a message of the reader says
`tg-reader <command>`, run `docker exec -it telegram-reader tg-reader-container <command>`.
Without the script, the reader finds no keyring.

Check it:

```
docker exec telegram-reader tg-reader-container status
```

## 5. Connect Claude Code

**Claude Code on the computer that runs Docker:**

```
claude mcp add --scope user telegram-reader -- docker exec -i telegram-reader tg-reader-container serve
```

The container must be running. Claude Code can then also run `docker exec` itself, and read the
secrets or change the lists. To stop that, add these lines to `permissions.deny` in
`~/.claude/settings.json` on the host. Claude can then not use Docker for other work either.

```
"Bash(docker *)",
"Bash(*/docker *)",
"Bash(sudo docker *)"
```

Like the lines below, they are not a security boundary.

**Claude Code inside the same container:**

```
claude mcp add --scope user telegram-reader -- tg-reader-container serve
```

The image does not hold Claude Code. Add it to the Dockerfile, or install it so that it lands
on the volume.

In this case, keep Claude away from the secrets. Add these lines to `permissions.deny` in
`~/.claude/settings.json`:

```
"Read(~/.telegram-reader/**)",
"Edit(~/.telegram-reader/**)"
```

They guard against accidents and against instructions hidden in chat text. They are not a
security boundary: a script can still read the files.

**A slow NAS:** the first start can take longer than Claude Code waits. Start Claude Code with a
longer wait, in milliseconds:

```
MCP_TIMEOUT=120000 claude
```

## Without Docker, or in a container that you already have

Install the packages as root (or put `sudo` in front), then
[uv](https://docs.astral.sh/uv/getting-started/installation/) as the user who runs the reader:

```
apt-get update
apt-get install -y dbus gnome-keyring ca-certificates
```

Install the reader with compiled bytecode, which makes the first start faster. Put the version
that the [Dockerfile](container/Dockerfile) names in place of `<version>`:

```
uv tool install --compile-bytecode --python 3.13 "telegram-reader==<version>"
```

Then copy the [start script](container/tg-reader-container.sh) to a folder that stays, and make
it executable. It calls the installed `tg-reader` (with none, it gets the pinned version with
`uvx`), and keeps everything in `~/.telegram-reader` (set `TG_READER_HOME` for another folder).
Use it for every command:

```
sh tg-reader-container.sh status
sh tg-reader-container.sh login
claude mcp add --scope user telegram-reader -- /full/path/tg-reader-container.sh serve
```

In a container that you can make again, mount the whole home folder of that user on a volume,
not single folders in it: Docker makes missing folders as root, and then the script or the reader
cannot write. The packages are lost with the container, so build them into its image, as the
[Dockerfile](container/Dockerfile) does. uv and a reader that you installed in the home folder
stay on the volume. The script takes that reader before one that an image holds, also a newer
one: to use the reader of the image, run `uv tool uninstall telegram-reader`. If the first process
of your container is a plain command such as `sleep`, start it with `docker run --init`.

## Update the version

With the image: build it again with the new version, then make the container again with the same
volume. The sign-in stays.

```
docker build -t telegram-reader --build-arg READER_VERSION=<version> docs/container
docker rm -f telegram-reader
docker run -d --name telegram-reader --restart unless-stopped \
  -v telegram-reader-home:/home/reader telegram-reader
```

Without Docker: run the `uv tool install` line above with the new version, and restart Claude
Code.
