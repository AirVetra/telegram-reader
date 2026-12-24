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

The server exposes these read-only tools:

- `find_chats`, `read_messages`, `read_around`, `read_replies`
- `search_chat`, `search_all_chats`, `search_public_posts`
- `unread_chats`, `unanswered_chats`, `unanswered_mentions`, `sent_chats`, `waiting_chats`
- `saved_tags`, `saved_by_tag`, `chat_folders`, `folder_chats`
- `attachment_text`, `list_topics`, `people_counts`, `read_period`, `poll_voters`
- `status`: call it first when another tool fails. It reports whether a sign-in
  is stored, whether the lists were found, and the server version, and says what
  to fix. It never contacts Telegram and never shows chat names, numbers, paths
  or keys.

The command line also provides `status`, `dialogs`, `calls`, and `logout`.

## Limits

Results are paged and bounded so one response stays manageable. Most list and
search tools return 20 results by default and cap requests at 50 or 100, depending
on the tool. `unanswered_mentions` returns 20 mentions by default and at most
50, checks at most 30 groups per call, and stops after 15 seconds; groups not
reached are counted in the last line of the answer. Messages are shortened when
needed and responses are capped at about 40,000 characters. Public-post search
is limited to hashtag searches and never joins a channel. Attachments are
limited to supported PDF, DOCX, and text files; they are read in memory and are
not retained.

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
