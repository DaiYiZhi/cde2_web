#!/usr/bin/env sh
# Receive the GMAT bridge token on stdin. No secret is accepted through argv,
# environment variables, URLs, logs, or files in the Windows source tree.
set -eu

config_home=${XDG_CONFIG_HOME:-"$HOME/.config"}
case "$config_home" in
    /*) ;;
    *)
        printf 'XDG_CONFIG_HOME must be absolute for CDE2 token sync\n' >&2
        exit 65
        ;;
esac

directory="$config_home/cde2"
target="$directory/gmat-bridge.token"
temporary="$directory/.gmat-bridge.token.$$"
umask 077
mkdir -p -- "$directory"
if [ -L "$directory" ] || [ -L "$target" ]; then
    printf 'CDE2 token target must not be a symbolic link\n' >&2
    exit 65
fi

token=
IFS= read -r token || true
if [ "${#token}" -lt 32 ]; then
    printf 'CDE2 token received on stdin is invalid\n' >&2
    exit 65
fi

cleanup() {
    rm -f -- "$temporary"
}
trap cleanup EXIT HUP INT TERM
printf '%s' "$token" > "$temporary"
unset token
chmod 600 "$temporary"
mv -f -- "$temporary" "$target"
trap - EXIT HUP INT TERM
test "$(stat -c '%a' "$target")" = "600"
