"""Machine-local desktop settings, merged atomically across commands and launches."""

from ..errors import RetouchingError
from ..imaging.export_settings import FORMATS, parse_settings
from ..json_io import atomic_json, exclusive_file, read_json
from ..storage.batch_paths import current_file_stamp

STATE_LIMIT = 4 * 1024 * 1024


class WorkspaceState:
    def __init__(self, path):
        self.path = path

    def read(self):
        with exclusive_file(self.path.with_suffix(".json.lock"), wait=3):
            return self._read()

    def _read(self):
        if not self.path.exists():
            return {"schema_version": 1}
        data = read_json(self.path, limit=STATE_LIMIT)
        if (not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1
                or data.keys() - {"schema_version", "pipeline", "preset", "sources", "windows", "batch",
                                  "curation", "appearance", "thumbnail_size", "operation_browser"}):
            raise RetouchingError("STATE_INVALID", f"Unsupported desktop state in {self.path}. Check its format.")
        return data

    def update(self, **changes):
        with exclusive_file(self.path.with_suffix(".json.lock"), wait=3):
            data = self._read()
            if "windows" in changes:
                windows = data.get("windows")
                changes["windows"] = {**(windows if isinstance(windows, dict) else {}), **changes["windows"]}
            order_changed = False
            if "curation" in changes:
                # Most recently used first, bounded independently of the size limit on the file.
                recent = data.get("curation", {})
                choices = changes["curation"] = dict(changes["curation"])
                if isinstance(recent, dict):
                    for scope, saved in recent.items():
                        if len(choices) >= 5:
                            break
                        choices.setdefault(scope, saved)
                    order_changed = tuple(choices) != tuple(recent)
            if order_changed or any(data.get(key) != value for key, value in changes.items()):
                atomic_json(self.path, {**data, **changes}, limit=STATE_LIMIT)

    def photo_choices(self, selection):
        recent = self.read().get("curation", {})
        if not isinstance(recent, dict):
            raise RetouchingError("PHOTO_CHOICES_INVALID", f"Invalid saved photo choices in {self.path}")
        return selection.restore(recent.get(selection.scope))

    def migrate(self, diagnostics):
        legacy = self.path.parent / ".state"
        if not legacy.is_dir() or legacy.resolve() != legacy:
            return
        with exclusive_file(self.path.with_suffix(".json.lock"), wait=3):
            data = self._read()
            additions = {}
            copied = {}
            for name, key in (("last-pipeline.json", "pipeline"), ("last-preset.json", "preset"),
                              ("session.json", "sources")):
                path = legacy / name
                if not path.exists():
                    continue
                try:
                    stamp = current_file_stamp(path)
                    value = read_json(path)
                    if key == "sources":
                        if (not isinstance(value, dict) or set(value) != {"sources", "schema_version"}
                                or type(value["schema_version"]) is not int or value["schema_version"] != 1
                                or not isinstance(value["sources"], list)):
                            raise ValueError("Invalid legacy source selection")
                        value = value["sources"]
                    if key in data and data[key] != value:
                        continue  # A newer selection takes precedence. Preserve the old file.
                    additions[key] = value
                    copied[path] = stamp
                except (OSError, RetouchingError, ValueError):
                    diagnostics.emit("STATE_MIGRATION_SKIPPED", "Could not import this legacy settings file.",
                                     component="application", level="WARNING", exc_info=True, state_path=path)
            if copied:
                if additions.keys() - data.keys():
                    atomic_json(self.path, {**data, **additions}, limit=STATE_LIMIT)
                for path, stamp in copied.items():
                    try:
                        if current_file_stamp(path) == stamp:
                            path.unlink()
                    except OSError:
                        diagnostics.emit("STATE_MIGRATION_CLEANUP_FAILED", "Imported settings. Could not remove the old file.",
                                         component="application", level="WARNING", exc_info=True, state_path=path)
                try:
                    if not any(legacy.iterdir()):
                        legacy.rmdir()
                except OSError:
                    diagnostics.emit("STATE_MIGRATION_CLEANUP_FAILED", "Imported settings. Could not remove the old directory.",
                                     component="application", level="WARNING", exc_info=True, state_path=legacy)

    def window_size(self, name):
        windows = self.read().get("windows", {})
        if isinstance(windows, dict) and name not in windows:
            return None
        size = windows.get(name) if isinstance(windows, dict) else None
        if (not isinstance(size, dict) or not all(type(size.get(key)) is int and 0 < size[key] <= 65535
                                                  for key in ("width", "height"))
                or type(size.get("maximized")) is not bool):
            raise RetouchingError("WINDOW_SIZE_INVALID", f"Invalid saved size for {name} in {self.path}")
        return size

    def batch_preferences(self):
        saved = self.read().get("batch", {})
        try:
            if not isinstance(saved, dict):
                raise ValueError("Expected a batch settings object")
            recursive = saved.get("recursive", False)
            destination = saved.get("destination", "")
            mode = saved.get("mode", "sequential")
            fmt = saved.get("format", "JPEG")
            options = saved.get("options", {})
            if (type(recursive) is not bool or not isinstance(destination, str)
                    or mode not in ("sequential", "staged") or fmt not in FORMATS or not isinstance(options, dict)):
                raise ValueError("Invalid source recursion, destination, processing mode or export format")
            settings = {name: parse_settings(options[name]) if name in options else cls()
                        for name, cls in FORMATS.items()}
            if any(item.format != name for name, item in settings.items()):
                raise ValueError("Saved export options do not match their format")
        except (TypeError, ValueError) as exc:
            raise RetouchingError("BATCH_SETTINGS_INVALID", f"Invalid batch settings in {self.path}: {exc}") from exc
        return recursive, destination, mode, fmt, settings
