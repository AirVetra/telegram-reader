# Windows

Windows is supported from version 1.4.0. It was checked on a real Windows 11 computer on 24 December 2026, with a real sign-in. The Claude desktop app (ordinary installer) was checked there with version 1.5.0 on the same day, and with 1.16.0 on 27 December 2026. Not checked yet: Windows 10 and the text of a Word file. This page is for Windows 10 and 11, on the computer itself (see "Servers, WSL and containers" below). Run the commands in Windows Terminal with PowerShell.

## Install

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). Get your API ID and API hash first: create them at [my.telegram.org](https://my.telegram.org) with the app title `Unofficial Telegram Reader`. Then sign in from your own Windows Terminal window:

```powershell
uvx telegram-reader login
```

It shows a QR code that you scan in the Telegram app on your phone (Settings, Devices, Link Desktop Device). In a window that cannot draw the code, it says so and draws nothing; use `uvx telegram-reader login --code` there. The sign-in is stored in the Windows Credential Manager under the name "Telegram Reader", and only on this computer. In Telegram's Devices list the session says "Windows PC".

From a copy of the source code instead: run `uv sync` in its folder, then `uv run tg-reader login`.

Some messages of the reader name a command as `tg-reader <command>`. With `uvx`, run `uvx telegram-reader <command>` instead.

## The lists

Keep the lists in a folder of their own in your user profile, on an NTFS drive of this computer, never on a shared or network drive:

```powershell
$lists = "$env:LOCALAPPDATA\Telegram Reader\lists"
New-Item -ItemType Directory -Force $lists
New-Item -ItemType File "$lists\excluded-chats.txt", "$lists\opened-chats.txt"
[Environment]::SetEnvironmentVariable("TG_READER_LISTS_FOLDER", $lists, "User")
$env:TG_READER_LISTS_FOLDER = $lists
```

The last two lines set `TG_READER_LISTS_FOLDER` for new terminal windows and for this one. Edit the lists with Notepad and save them as UTF-8. Do not write them with `>` or `Out-File` in Windows PowerShell 5.1: it writes UTF-16, which the reader refuses, and then nothing can be read.

## Claude Code

```powershell
claude mcp add --scope user telegram-reader -e "TG_READER_LISTS_FOLDER=$env:TG_READER_LISTS_FOLDER" '--' uvx telegram-reader serve
```

Run `claude mcp list` to check that `telegram-reader` is connected. From a copy of the source code, end the command with `'--' uv run --directory <path of the folder> tg-reader serve`.

## Claude desktop app

The easiest way to open the app's local servers file is the app itself: Settings, then Developer, then Edit Config (not checked by us in the current version). The file is in one of two places:

- The app from the Microsoft Store: `%LOCALAPPDATA%\Claude-Data\<package family in lower case>\claude_desktop_config.json`, for example in `Claude-Data\anthropicpbc.claude_fnn82j28hfe8t`. Checked with version 20.3155.1.0 on 27 December 2026.
- The app from the ordinary installer: `%APPDATA%\Claude\claude_desktop_config.json`. Checked with version 20.3715.0.0.

Add one entry to that file. Write each backslash twice:

```json
{
  "mcpServers": {
    "telegram-reader": {
      "command": "C:\\Users\\<you>\\.local\\bin\\uvx.exe",
      "args": ["telegram-reader", "serve"],
      "env": {
        "TG_READER_LISTS_FOLDER": "C:\\Users\\<you>\\AppData\\Local\\Telegram Reader\\lists"
      }
    }
  }
}
```

The path of `uvx` is what `(Get-Command uvx).Source` prints. Then quit the app completely (also from the tray) and open it again. If the reader does not appear, check that you changed the file of your kind of app.

## The call log

The log is `%LOCALAPPDATA%\tg-reader\Logs\calls.log`. It holds chat numbers, no names and no text. Read it in your own terminal with `uvx telegram-reader calls`. On Windows, `status` learns that the log cannot be written only from a write that failed.

## Who can read your files

The lists and the call log are in your user profile, where Windows gives other ordinary users of the computer no access. The reader does not check or set the access rights itself. An administrator can read them.

## What other programs can read

- **Windows:** any program that runs as you can read the stored sign-in from the Credential Manager, without a question. This includes a script that Claude writes and runs.
- **macOS:** the Keychain asks before a different program reads the item. A script run by the same Python program can read it without a question.
- **Linux:** any program that runs as you can read the keyring while it is unlocked, without a question.
- **All three:** an administrator, or harmful software that runs as you, can take the account. Ending the session in Telegram (Settings, Devices) stops it.

## Deny rules for Claude Code on Windows

Add these rules to `%USERPROFILE%\.claude\settings.json`; merge them into the `permissions` object you have. In the three `Edit(//<lists folder>/...)` rules, replace `<lists folder>` with `c/Users/<you>/AppData/Local/Telegram Reader/lists`, so that each of these rules starts with `//c/`.

```json
{
  "permissions": {
    "deny": [
      "Bash(tg-reader login*)",
      "Bash(uv run tg-reader login*)",
      "Bash(uv run --directory * tg-reader login*)",
      "Bash(uvx telegram-reader login*)",
      "Bash(*tg-reader.exe login*)",
      "Bash(*telegram-reader.exe login*)",
      "Bash(python -m tg_reader login*)",
      "Bash(py -m tg_reader login*)",
      "Bash(uv run python -m tg_reader login*)",
      "Bash(cmdkey *)",
      "Bash(cmdkey.exe *)",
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
      "PowerShell(*>*excluded-chats.txt*)",
      "PowerShell(*>*opened-chats.txt*)",
      "PowerShell(*>*known-chats.json*)",
      "Bash(git clean*)",
      "Bash(*tg-reader*Logs*)",
      "Bash(*tg-reader*calls*)",
      "Bash(*telegram-reader calls*)",
      "Bash(*tg_reader calls*)",
      "PowerShell(*tg-reader login*)",
      "PowerShell(*telegram-reader login*)",
      "PowerShell(*tg_reader login*)",
      "PowerShell(*telegram-reader.exe login*)",
      "PowerShell(tg-reader login*)",
      "PowerShell(uv run tg-reader login*)",
      "PowerShell(uv run --directory * tg-reader login*)",
      "PowerShell(uvx telegram-reader login*)",
      "PowerShell(*tg-reader.exe login*)",
      "PowerShell(python -m tg_reader login*)",
      "PowerShell(py -m tg_reader login*)",
      "PowerShell(uv run python -m tg_reader login*)",
      "PowerShell(cmdkey *)",
      "PowerShell(cmdkey.exe *)",
      "PowerShell(*keyring get *)",
      "PowerShell(*keyring set *)",
      "PowerShell(*keyring del *)",
      "PowerShell(Tee-Object *excluded-chats.txt*)",
      "PowerShell(Tee-Object *opened-chats.txt*)",
      "PowerShell(Tee-Object *known-chats.json*)",
      "PowerShell(git clean*)",
      "PowerShell(*tg-reader*Logs*)",
      "PowerShell(*tg-reader*calls*)",
      "PowerShell(*telegram-reader calls*)",
      "PowerShell(*tg_reader calls*)",
      "Bash(winpty *)",
      "Bash(script *)",
      "Read(~/AppData/Local/tg-reader/**)",
      "Edit(~/AppData/Local/tg-reader/**)",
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
      "PowerShell(Remove-Item *excluded-chats.txt*)",
      "PowerShell(Set-Content *excluded-chats.txt*)",
      "PowerShell(Add-Content *excluded-chats.txt*)",
      "PowerShell(Out-File *excluded-chats.txt*)",
      "PowerShell(Clear-Content *excluded-chats.txt*)",
      "PowerShell(Copy-Item *excluded-chats.txt*)",
      "PowerShell(Move-Item *excluded-chats.txt*)",
      "PowerShell(Rename-Item *excluded-chats.txt*)",
      "PowerShell(New-Item *excluded-chats.txt*)",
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
      "PowerShell(Remove-Item *opened-chats.txt*)",
      "PowerShell(Set-Content *opened-chats.txt*)",
      "PowerShell(Add-Content *opened-chats.txt*)",
      "PowerShell(Out-File *opened-chats.txt*)",
      "PowerShell(Clear-Content *opened-chats.txt*)",
      "PowerShell(Copy-Item *opened-chats.txt*)",
      "PowerShell(Move-Item *opened-chats.txt*)",
      "PowerShell(Rename-Item *opened-chats.txt*)",
      "PowerShell(New-Item *opened-chats.txt*)",
      "Edit(//<lists folder>/known-chats.json)",
      "Bash(rm *known-chats.json*)",
      "Bash(mv *known-chats.json*)",
      "Bash(cp *known-chats.json*)",
      "Bash(ln *known-chats.json*)",
      "Bash(truncate *known-chats.json*)",
      "Bash(dd *known-chats.json*)",
      "Bash(tee *known-chats.json*)",
      "Bash(sed *-i*known-chats.json*)",
      "Bash(perl *-i*known-chats.json*)",
      "PowerShell(Remove-Item *known-chats.json*)",
      "PowerShell(Set-Content *known-chats.json*)",
      "PowerShell(Add-Content *known-chats.json*)",
      "PowerShell(Out-File *known-chats.json*)",
      "PowerShell(Clear-Content *known-chats.json*)",
      "PowerShell(Copy-Item *known-chats.json*)",
      "PowerShell(Move-Item *known-chats.json*)",
      "PowerShell(Rename-Item *known-chats.json*)",
      "PowerShell(New-Item *known-chats.json*)"
    ]
  }
}
```

The rules do not allow the reader's tools in advance, so Claude Code asks before it uses one. To stop these questions, add `"mcp__telegram-reader__*"` to `permissions.allow` yourself. One tool still asks each time: `voice_model_download`, which downloads the speech model.

Limits of these rules. They match the text of a command, so they are a guard against accidents and against instructions hidden in chat text, not a security boundary. A command wrapped in another shell, a command built from variables, or a script is not caught. The `login` command also refuses to run without a terminal.

One more gap on Windows: the separate process that reads PDF, Word, spreadsheet and presentation files has limits on time and memory, and it cannot start other programs, but Windows gives no simple way to stop it from writing files.

## Remove the reader

`uvx telegram-reader@latest uninstall` signs out and deletes what the reader stored. The steps are in the [README](https://github.com/AirVetra/telegram-reader/blob/main/README.md#remove-the-reader).

A reader started by the Claude app can write its log to a private folder of that app: `%LOCALAPPDATA%\Packages\AnthropicPBC.Claude_...\LocalCache\Local\tg-reader` for the app from the Microsoft Store, and `%LOCALAPPDATA%\Packages\Claude_...\LocalCache\Local\tg-reader` for the app from the ordinary installer. The same is expected for the speech model. The command looks there too, and in the same way for a lists folder under `%LOCALAPPDATA%` or `%APPDATA%`. It opens no other package, so check by hand if another AI app from the Store used the reader.

The deletion of files was checked on Windows 11 on 27 December 2026 with test files, for both kinds of the app. Not checked on a real Windows computer: the sign-out as part of this command.

## Servers, WSL and containers

A Debian or Ubuntu container, a NAS or another server without a desktop has no keyring of its own, and without one `login` refuses and stores nothing. [Telegram Reader in a container or on a NAS](container.md) says how to run GNOME Keyring there, and which protection is weaker than on a desktop. Windows Subsystem for Linux (WSL) is not supported. If you work in WSL, install the reader on Windows itself.
