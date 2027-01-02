#!/bin/sh
# Start Telegram Reader in a container or on a NAS, with no desktop: it starts a D-Bus session,
# unlocks GNOME Keyring with a password from a file, and runs the reader inside that session.
#
#   tg-reader-container.sh status | login | serve | logout | ...
#
# Everything to keep is in one folder, $HOME/.telegram-reader (or $TG_READER_HOME):
#   .kp    the password of the keyring (mode 600), made on the first start, never printed
#   data/  the keyring with the sign-in, and the speech model
#   lists/ excluded-chats.txt, opened-chats.txt and known-chats.json
# Nothing is written to standard output, which `serve` uses to talk to Claude.
set -eu
umask 077

B="${TG_READER_HOME:-$HOME/.telegram-reader}"
export B
export PATH="$HOME/.local/bin:$PATH"
export XDG_DATA_HOME="$B/data"
export TG_READER_LISTS_FOLDER="$B/lists"

mkdir -p "$B/data" "$B/lists"
chmod 700 "$B" "$B/data" "$B/lists"

# A new password could not open an old keyring. The keyring is looked for first: it is made
# only after the password is in place, also by another start at the same time.
if [ -e "$XDG_DATA_HOME/keyrings/login.keyring" ] && [ ! -s "$B/.kp" ]; then
    echo "The password file $B/.kp is missing, but a keyring exists. Put the file back," \
        "or delete $XDG_DATA_HOME/keyrings and sign in again." >&2
    exit 1
fi
if [ ! -s "$B/.kp" ]; then
    new="$(mktemp "$B/.kp.XXXXXX")"
    head -c 32 /dev/urandom | base64 | tr -d '\n' >"$new"
    [ -s "$new" ] || { echo "Could not make a password for the keyring." >&2; exit 1; }
    # `ln` never replaces a file: of two first starts at once, one password wins.
    ln "$new" "$B/.kp" 2>/dev/null || true
    rm -f "$new"
    if [ ! -s "$B/.kp" ]; then
        echo "Could not make $B/.kp. The folder must take hard links; remove an empty .kp." >&2
        exit 1
    fi
fi
chmod 600 "$B/.kp"

XDG_RUNTIME_DIR="$(mktemp -d /tmp/tg-run.XXXXXX)"
export XDG_RUNTIME_DIR
trap 'rm -rf "$XDG_RUNTIME_DIR"' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# An installed reader (one in ~/.local/bin comes before one of the image); without one, uvx.
if command -v tg-reader >/dev/null 2>&1; then
    set -- tg-reader "$@"
else
    set -- uvx --python 3.13 "telegram-reader@${TG_READER_VERSION:-1.19.2}" "$@"
fi

dbus-run-session -- sh -c '
    gnome-keyring-daemon --unlock --components=secrets <"$B/.kp" >/dev/null 2>&1
    # It returns before the keyring is unlocked and its service is up, and a wrong password does
    # not show in the exit status. So the keyring itself is asked, for up to 20 s.
    deadline=$(($(date +%s) + 20))
    while :; do
        left=$((deadline - $(date +%s)))
        [ "$left" -gt 0 ] || break
        locked="$(dbus-send --session --print-reply --reply-timeout=$((left * 1000)) \
            --dest=org.freedesktop.secrets /org/freedesktop/secrets/aliases/default \
            org.freedesktop.DBus.Properties.Get \
            string:org.freedesktop.Secret.Collection string:Locked 2>/dev/null)"
        case "$locked" in *"boolean false"*) break ;; esac
        sleep 1
    done
    case "$locked" in
        *"boolean false"*) ;;
        *"boolean true"*) echo "The keyring is locked: the password in $B/.kp does not open" \
            "it." >&2 ;;
        *) echo "GNOME Keyring has not answered yet. This can be normal on a slow computer:" \
            "try again before you change anything." >&2 ;;
    esac
    exec "$@"' sh "$@"
