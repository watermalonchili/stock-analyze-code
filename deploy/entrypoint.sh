#!/bin/sh
set -eu
for file in modeListSelf.json brush_history.json; do
    if [ ! -f "/state/$file" ]; then
        if [ -f "/app/$file" ]; then
            cp "/app/$file" "/state/$file"
        elif [ "$file" = modeListSelf.json ]; then
            printf '[]\n' > "/state/$file"
        else
            printf '{}\n' > "/state/$file"
        fi
    fi
    ln -sfn "/state/$file" "/app/$file"
done
for file in /weights/*.pt /weights/*.pth; do
    [ -f "$file" ] || continue
    ln -sfn "$file" "/app/$(basename "$file")"
done
exec "$@"
