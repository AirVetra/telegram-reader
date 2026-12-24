# Unofficial Telegram Reader
<!-- mcp-name: io.github.AirVetra/telegram-reader -->

[![AirVetra/telegram-reader MCP server](https://glama.ai/mcp/servers/AirVetra/telegram-reader/badges/score.svg)](https://glama.ai/mcp/servers/AirVetra/telegram-reader)

`telegram-reader` is a private, read-only Telegram MCP server for using your own
Telegram account with Claude Code, the Claude desktop app, and Cowork tasks that
run on your Mac. It reads chat metadata and messages through Telegram's API; it
never sends, edits, deletes, forwards, or marks messages as read. This is an
unofficial client: it is not made by Telegram and is not affiliated with Telegram.

## Privacy

You control an exclusion list. Excluded chats and people are omitted from results,
including forwarded sender names. The server keeps credentials in the operating
system keychain and never writes message text or attachment content to disk.
The call log and the list files hold chat numbers, on your Mac only. Each
request is read-only; unread state is not changed.

This project is intended for one local user and one Telegram account. Treat your
API credentials, sign-in session, and Telegram data as private.

The included `.claude/settings.json` adds Claude Code deny rules for the exclusion
list and local call log. Keep those rules enabled when using Claude Code so an
assistant cannot edit, delete, or read those private files. The Claude desktop
app and Cowork do not read these project rules, so keep the list files in a
dedicated folder outside every project (see "Connect the reader to the Claude
desktop app").

## Telegram's terms and AI

Read this section before you sign in.

The reader passes messages from your chats to the AI app that you connect, and
that app sends them to its AI provider. Two rules in Telegram's
[API terms](https://core.telegram.org/api/terms) may apply to this use (checked
on 24 December 2026):

- **AI use (section 1.5).** Telegram data must not be used for the "development,
  enhancement or deployment of artificial intelligence". The section does not say
  whether this covers an assistant that reads your chats at your request.
  Telegram's [content licensing terms](https://telegram.org/tos/content-licensing)
  allow exceptions only when all relevant users agree, for each chat separately.
- **Read status (section 1.4).** Apps must not interfere with the read status of
  messages. The reader sends no read confirmation, so a chat stays unread after
  the AI app reads it, and the sender sees no sign that it was read. Telegram
  could decide that this breaks the rule.

If Telegram decides that an app breaks its terms, it notifies the account
responsible for the app. It can end the API access if the problem is not fixed
within 10 days. You sign in with an `api_id` from your account, so this could
affect you.

We do not know Telegram's position on tools like this one. This section is not
legal advice.

Before you use the reader:

- Decide whether you accept this risk.
- Add chats to the exclusion list if the people in them would not expect an AI
  app to read their messages. Work and client chats are common examples.
- Check how your AI provider stores and uses the messages it receives.
- Do not use the reader to collect training data or to build datasets.

## Install and sign in

The reader runs on macOS only today: the sign-in is stored in the macOS
Keychain. Install [uv](https://docs.astral.sh/uv/) and Python 3.13 or newer (the
repository pins 3.15 for uv, and uv can install it for you), then run:

```sh
uv sync
```

Create an `api_id` and `api_hash` at [my.telegram.org](https://my.telegram.org)
with the app title `Unofficial Telegram Reader`, and keep both values private.

Create the two list files before the first `serve`, `status` or `dialogs`. An
empty exclusion list excludes nothing and an empty opened list is the default
mode; a missing file closes every chat on purpose:

```sh
touch excluded-chats.txt opened-chats.txt
```

Sign in interactively:

```sh
uv run tg-reader login
```

The default flow uses a QR code. Use `uv run tg-reader login --code` if needed.
The sign-in command must be run by you in your own terminal.

## Install from PyPI

Install the published package:

```text
uvx telegram-reader login
```

Run that in your own terminal. It asks for your API ID and API hash, shows a QR code you scan in the Telegram app on your phone, and stores the sign-in in the macOS Keychain. The sign-in is for your own account only.

Then connect Claude Code:

```text
claude mcp add --scope user telegram-reader -e TG_READER_LISTS_FOLDER=<absolute path to a private folder outside every project> -- uvx telegram-reader serve
```

`TG_READER_LISTS_FOLDER` is required with uvx: `uvx telegram-reader serve` starts in the client's working folder, so the default lists location is unpredictable. Name an absolute path to a folder outside every project that holds `excluded-chats.txt`, `opened-chats.txt` and `known-chats.json` (create the two list files empty first; `known-chats.json` is written in review mode).

For the Claude desktop app, add one entry to `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "telegram-reader": {
      "command": "<absolute path to uvx>",
      "args": [
        "telegram-reader",
        "serve"
      ],
      "env": {
        "TG_READER_LISTS_FOLDER": "<absolute path to a private folder outside every project>"
      }
    }
  }
}
```

`TG_READER_LISTS_FOLDER` is required with uvx for the same reason. The app uses the same sign-in as Claude Code; never run `tg-reader login` for the desktop app.

## Connect the reader to Claude Code

```sh
claude mcp add --scope user telegram-reader -- uv run --directory /path/to/telegram-reader tg-reader serve
```

## Connect the reader to the Claude desktop app

The Claude desktop app can start the same reader by itself, with the same tools
and the same sign-in. Do this once.

1. Keep the three list files (`excluded-chats.txt`, `opened-chats.txt`,
   `known-chats.json` once it exists) in a dedicated folder outside every project, so no
   connected folder can reach them. In your own terminal:

   ```sh
   mkdir -p "$HOME/Library/Application Support/Telegram Reader/lists"
   chmod 700 "$HOME/Library/Application Support/Telegram Reader/lists"
   mv excluded-chats.txt opened-chats.txt "$HOME/Library/Application Support/Telegram Reader/lists/"
   if [ -f known-chats.json ]; then mv known-chats.json "$HOME/Library/Application Support/Telegram Reader/lists/"; fi
   ```

   That folder is the lists folder. Never connect it to Cowork.

2. Add this entry to the app's local servers file,
   `~/Library/Application Support/Claude/claude_desktop_config.json` (Settings,
   Developer, Edit Config opens it). Use absolute paths everywhere, because the
   app does not start the server in this folder:

   ```json
   {
     "mcpServers": {
       "telegram-reader": {
         "command": "<absolute path to the uv program>",
         "args": [
           "run",
           "--directory",
           "<absolute path to this repository>",
           "tg-reader",
           "serve"
         ],
         "env": {
           "TG_READER_LISTS_FOLDER": "<absolute path to the lists folder>"
         }
       }
     }
   }
   ```

   `which uv` prints the path of `uv`. Set `TG_READER_LISTS_FOLDER` to the same
   folder for Claude Code too:

   ```sh
   claude mcp add --scope user telegram-reader -e TG_READER_LISTS_FOLDER=<lists folder> -- uv run --directory <repository> tg-reader serve
   ```

3. Fully quit the app (not only close its window) and open it again. The reader
   should show as connected.

The app uses the same sign-in as Claude Code. Never run `tg-reader login` again
for the app: there is no second login.

### Cowork

A Cowork task that runs on your computer can use the reader: it starts the same
server from the app's entry and gets the same tools and answers. A task that
runs in the cloud cannot, because the reader is a local program with no network
address and a cloud task cannot start a program on your Mac. Never connect the
lists folder to Cowork.

## Tools

The server exposes twenty-three read-only tools:

- `find_chats`, `read_messages`, `read_around`, `read_replies`
- `search_chat`, `search_all_chats`, `search_public_posts`
- `unread_chats`, `unanswered_chats`, `unanswered_mentions`, `sent_chats`, `waiting_chats`
- `saved_tags`, `saved_by_tag`, `chat_folders`, `folder_chats`
- `attachment_text`, `list_topics`, `people_counts`, `read_period`, `poll_voters`
- `folder_digest`: the latest messages of every chat of one Telegram folder
- `status`: call it first when another tool fails. It reports whether a sign-in
  is stored, whether the lists were found, and the server version, and says what
  to fix. It never contacts Telegram and never shows chat names, numbers, paths
  or keys.

The command line also provides `status`, `dialogs`, `calls`, and `logout`.

### Finding chats by name

`find_chats` takes a part of a chat name or @name. A word written in Cyrillic
letters also matches the same word written in Latin letters, and the other way
round, in the spellings that names commonly use (for example "Кино" finds "Kino",
and "Dmitry" finds "Дмитрий"). Chats whose whole name equals the text come first.

When no chat matches the whole text and the text has two or more words, the
answer says so and then lists chats that hold at least one of its words of 4 or
more letters: at most 10, with the most matching words first.

### Unread count of one chat

`unread_chats` has an optional `chat` input: a chat number, an @name of a chat
you are in, or a part of a chat name, matched like `find_chats` (without the
search by single words). The answer is then only the unread state of the matching
chats, at most 20. A chat with nothing unread shows "unread 0", muted chats are
also shown, and the other inputs do not apply.

### Folder digest

`folder_digest` returns the latest messages of every chat of one Telegram folder
for a period, so that your AI app can write a summary. Input `folder` is the
folder name as `chat_folders` shows it. Optional inputs are `since_hours` or
`since` (the last 24 hours by default), `per_chat` (1 to 10 messages per chat,
5 by default) and `after_chat`, which reads the next part of a cut answer.

One call reads at most 30 chats and takes at most 60 seconds, not counting the
waits that Telegram asks for. When the number of chats, the time, the size of the
answer or a long wait stops the answer early, the last lines say so. Excluded
chats and chats that are not opened are left out.

## Limits

Results are paged and bounded so one response stays manageable. Most list and
search tools return 20 results by default and cap requests at 50 or 100, depending
on the tool. `unanswered_mentions` returns 20 mentions by default and at most
50, checks at most 30 groups per call, and stops after 15 seconds; groups not
reached are counted in the last line of the answer. Messages are shortened when
needed and responses are capped at about 40,000 characters. Public-post search
is limited to hashtag searches and never joins a channel.

`attachment_text` reads the text of PDF, DOCX, XLSX, PPTX and plain text files
(txt, md, csv, tsv, json, log). Old formats (XLS, PPT, DOC), macro-enabled files
and the strict Open XML format are not read. In XLSX and PPTX files, charts,
pictures, SmartArt and comments are not read, and a hidden sheet or slide is only
named. A file can be at most 20 MB, and one request returns at most 15,000
characters of each file. Files are read in memory and are not retained.

## Tests and development

The test suite uses a scripted Telegram client and an in-memory keyring. It never
contacts Telegram or the real system keychain:

```sh
PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring uv run pytest -q
```

Lint, formatting, and type checks:

```sh
PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring uv run ruff check -q .
PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring uv run ruff format --check .
PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring uv run mypy src
```

## License

MIT. See [LICENSE](LICENSE).
