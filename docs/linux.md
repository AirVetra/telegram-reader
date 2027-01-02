# Linux

Linux is supported from version 1.4.0. It was checked on a real Ubuntu 26.04 desktop with GNOME Keyring on 24 December 2026, with a real sign-in. Not checked yet: KDE with KWallet, and the Claude desktop app. This page is for a Linux desktop with a Secret Service keyring: GNOME Keyring, or KWallet with its Secret Service turned on (see "Servers, WSL and containers" below). Run the commands in a terminal of the desktop.

## Install

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). Get your API ID and API hash first: create them at [my.telegram.org](https://my.telegram.org) with the app title `Unofficial Telegram Reader`. Then sign in from your own terminal window:

```bash
uvx telegram-reader login
```

It first prints one warning line:

```text
Note: other programs of your user can read an unlocked keyring, and a keyring without a password is not encrypted on disk.
```

Then it shows a QR code that you scan in the Telegram app on your phone (Settings, Devices, Link Desktop Device). The sign-in is stored in the desktop keyring under the name "Telegram Reader", and only on this computer. In Telegram's Devices list the session says "Linux PC". If the keyring is locked, `login` asks the desktop to unlock it; with no desktop session it stops and stores nothing.

From a copy of the source code instead: run `uv sync` in its folder, then `uv run tg-reader login`.

Some messages of the reader name a command as `tg-reader <command>`. With `uvx`, run `uvx telegram-reader <command>` instead.

## The lists

Keep the lists in a folder of their own in your home folder, never on a shared or network folder:

```bash
lists="$HOME/.local/share/Telegram Reader/lists"
mkdir -p "$lists"
touch "$lists/excluded-chats.txt" "$lists/opened-chats.txt"
export TG_READER_LISTS_FOLDER="$lists"
```

The last line sets `TG_READER_LISTS_FOLDER` for this terminal window; add it to `~/.profile` (or your shell's start file) so that later windows get it too. Edit the lists as UTF-8 text.

## Claude Code

```bash
claude mcp add --scope user telegram-reader -e "TG_READER_LISTS_FOLDER=$TG_READER_LISTS_FOLDER" '--' uvx telegram-reader serve
```

Run `claude mcp list` to check that `telegram-reader` is connected. From a copy of the source code, end the command with `'--' uv run --directory <path of the folder> tg-reader serve`.

## Claude desktop app

Add one entry to `~/.config/Claude/claude_desktop_config.json` (the app for Linux is in beta, for Ubuntu and Debian):

```json
{
  "mcpServers": {
    "telegram-reader": {
      "command": "<absolute path to uvx>",
      "args": ["telegram-reader", "serve"],
      "env": {
        "TG_READER_LISTS_FOLDER": "/home/<you>/.local/share/Telegram Reader/lists"
      }
    }
  }
}
```

Then quit the app completely and open it again.

## The call log

The log is `~/.local/state/tg-reader/calls.log`. It holds chat numbers, no names and no text. Read it in your own terminal with `uvx telegram-reader calls`. The folder does not move with `XDG_STATE_HOME`; it is always `~/.local/state/tg-reader`, so the deny rules can name a fixed path.

## Who can read your files

The lists and the call log are in your home folder, which other ordinary users of the computer cannot enter on most Linux desktops. The reader does not check or set the access rights itself. The administrator (root) can read them.

## What other programs can read

- **Linux:** any program that runs as you can read the keyring while it is unlocked, without a question. This includes a script that Claude writes and runs.
- **All three:** an administrator, or harmful software that runs as you, can take the account. Ending the session in Telegram (Settings, Devices) stops it.

## Deny rules for Claude Code on Linux

Add these rules to `~/.claude/settings.json`; merge them into the `permissions` object you have. They also close `secret-tool` and the `keyring` command, which can print a secret from the keyring. In the three `Edit(//<lists folder>/...)` rules, replace `<lists folder>` with `home/<you>/.local/share/Telegram Reader/lists`, so that each of these rules starts with `//`.

```json
{
  "permissions": {
    "deny": [
      "Bash(*tg-reader login*)",
      "Bash(*telegram-reader login*)",
      "Bash(*tg_reader login*)",
      "Bash(secret-tool *)",
      "Bash(*secret-tool *)",
      "Bash(keyring get *)",
      "Bash(uv run keyring get *)",
      "Bash(uvx keyring get *)",
      "Bash(*/keyring get *)",
      "Bash(*-m keyring get *)",
      "Bash(keyring set *)",
      "Bash(uv run keyring set *)",
      "Bash(uvx keyring set *)",
      "Bash(*/keyring set *)",
      "Bash(*-m keyring set *)",
      "Bash(keyring del *)",
      "Bash(uv run keyring del *)",
      "Bash(uvx keyring del *)",
      "Bash(*/keyring del *)",
      "Bash(*-m keyring del *)",
      "Bash(*>*excluded-chats.txt*)",
      "Bash(*>*opened-chats.txt*)",
      "Bash(*>*known-chats.json*)",
      "Bash(git clean*)",
      "Bash(*tg-reader/calls*)",
      "Bash(*tg-reader calls*)",
      "Bash(*telegram-reader calls*)",
      "Bash(*tg_reader calls*)",
      "Read(~/.local/state/tg-reader/**)",
      "Edit(~/.local/state/tg-reader/**)",
      "Edit(//<lists folder>/excluded-chats.txt)",
      "Bash(rm *excluded-chats.txt*)",
      "Bash(mv *excluded-chats.txt*)",
      "Bash(cp *excluded-chats.txt*)",
      "Bash(ln *excluded-chats.txt*)",
      "Bash(truncate *excluded-chats.txt*)",
      "Bash(dd *excluded-chats.txt*)",
      "Bash(tee *excluded-chats.txt*)",
      "Bash(sed *-i*excluded-chats.txt*)",
      "Bash(perl *-i*excluded-chats.txt*)",
      "Edit(//<lists folder>/opened-chats.txt)",
      "Bash(rm *opened-chats.txt*)",
      "Bash(mv *opened-chats.txt*)",
      "Bash(cp *opened-chats.txt*)",
      "Bash(ln *opened-chats.txt*)",
      "Bash(truncate *opened-chats.txt*)",
      "Bash(dd *opened-chats.txt*)",
      "Bash(tee *opened-chats.txt*)",
      "Bash(sed *-i*opened-chats.txt*)",
      "Bash(perl *-i*opened-chats.txt*)",
      "Edit(//<lists folder>/known-chats.json)",
      "Bash(rm *known-chats.json*)",
      "Bash(mv *known-chats.json*)",
      "Bash(cp *known-chats.json*)",
      "Bash(ln *known-chats.json*)",
      "Bash(truncate *known-chats.json*)",
      "Bash(dd *known-chats.json*)",
      "Bash(tee *known-chats.json*)",
      "Bash(sed *-i*known-chats.json*)",
      "Bash(perl *-i*known-chats.json*)"
    ]
  }
}
```

The rules do not allow the reader's tools in advance, so Claude Code asks before it uses one. To stop these questions, add `"mcp__telegram-reader__*"` to `permissions.allow` yourself. One tool still asks each time: `voice_model_download`, which downloads the speech model.

Limits of these rules. They match the text of a command, so they are a guard against accidents and against instructions hidden in chat text, not a security boundary. A command wrapped in another shell, a command built from variables, or a script is not caught. The `login` command also refuses to run without a terminal.

## Servers, WSL and containers

A Debian or Ubuntu container, a NAS or another server without a desktop has no keyring of its own, and without one `login` refuses and stores nothing. [Telegram Reader in a container or on a NAS](container.md) says how to run GNOME Keyring there, and which protection is weaker than on a desktop. Windows Subsystem for Linux (WSL) is not supported. If you work in WSL, install the reader on Windows itself (see [Windows](windows.md)).
