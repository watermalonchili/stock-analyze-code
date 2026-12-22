"""Thread-safe JSON updates; keep Docker's persistent state symlinks intact."""
import json
import os
import tempfile
from threading import RLock


STATE_LOCK = RLock()


def read_state(path, default):
    with STATE_LOCK:
        if not os.path.isfile(path):
            return default
        with open(path, encoding='utf-8') as stream:
            return json.load(stream)


def write_state(path, value):
    with STATE_LOCK:
        target = os.path.realpath(path)
        directory = os.path.dirname(target)
        os.makedirs(directory, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=directory,
                                             delete=False) as stream:
                temporary = stream.name
                json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
