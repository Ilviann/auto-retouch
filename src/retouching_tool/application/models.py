"""On-demand provisioning of the registered operations' publisher checkpoints."""

from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

from .. import __version__
from ..errors import RetouchingError
from ..pipeline.assets import AssetIssue, ModelFile, ModelManifest
from ..storage.batch_paths import create_directory_chain, file_identity, resolve_folder


@dataclass(frozen=True)
class ModelStatus:
    model: ModelManifest
    operations: tuple[str, ...]
    issues: tuple[AssetIssue, ...]
    missing: tuple[ModelFile, ...]

    @property
    def downloadable(self):
        return bool(self.missing) and all(f.download_url for f in self.missing) and all(
            issue.code == "MODEL_MISSING" for issue in self.issues)


@dataclass(frozen=True)
class TransferProgress:
    filename: str
    received: int
    total: int


def _check_url(url):
    address = urlsplit(url)
    allowed = ("huggingface.co", "hf.co", "modelscope.ai")
    release = (address.hostname == "github.com" and address.path.startswith("/swz30/Restormer/releases/download/"))
    asset = address.hostname == "release-assets.githubusercontent.com"
    if (address.scheme != "https" or not address.hostname or address.username is not None
            or address.port not in (443, None)
            or not (release or asset or any(address.hostname == host or address.hostname.endswith("." + host)
                                            for host in allowed))):
        raise RetouchingError("MODEL_DOWNLOAD_ORIGIN", "The publisher redirected to an unrecognized location. "
                              "Use the model page to install the verified files manually.")


class _PublisherRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _publisher_stream(url):
    _check_url(url)
    request = Request(url, headers={"User-Agent": f"Auto-ReTouch/{__version__}", "Accept-Encoding": "identity"})
    return build_opener(_PublisherRedirect).open(request, timeout=20)


def _check_canceled(cancel):
    if cancel.is_set():
        raise RetouchingError("MODEL_DOWNLOAD_CANCELED", "Download canceled.")


class ModelLibrary:
    def __init__(self, editor):
        self.editor = editor

    def _entries(self):
        by_model = {}
        for descriptor in self.editor.registry.descriptors():
            for ref in descriptor.model_refs:
                by_model.setdefault(ref, []).append(descriptor.title)
        return by_model

    def inspect(self, ref):
        operations = self._entries().get(ref)
        model = self.editor.catalog.manifest(ref)
        if not operations or model is None:
            raise RetouchingError("MODEL_UNKNOWN", f"No registered download for {ref}.")
        root = self.editor.checkpoints
        # The installation inventory is independent of the selected runtime.
        issues = self.editor.catalog.check(ref, root, model.backends[0])
        missing = {issue.path for issue in issues if issue.code == "MODEL_MISSING"}
        for issue in issues:
            if issue.code != "MODEL_MISSING":
                self.editor.diagnostics.emit(issue.code, issue.message, component="models", level="WARNING",
                    model_ref=ref, model_path=issue.path, technical_cause=issue.technical_cause)
        return ModelStatus(model, tuple(operations), issues,
                           tuple(item for item in model.files if root / item.relative_path in missing))

    def inventory(self):
        entries = self._entries()
        return tuple(self.inspect(ref) for ref in sorted(entries, key=lambda key: entries[key][0].casefold()))

    def download(self, ref, progress, cancel):
        """Install only absent files after a user request. No URL or path comes from a pipeline."""
        diagnostics = self.editor.diagnostics
        context = dict(component="models", model_ref=ref, checkpoint_folder=self.editor.checkpoints)
        try:
            status = self.inspect(ref)
            if not status.issues:
                return status
            if not status.downloadable:
                raise RetouchingError("MODEL_DOWNLOAD_UNAVAILABLE",
                    "Move any incorrect files aside and check folder access before downloading.")
            root = self.editor.checkpoints
            total = sum(item.size_bytes for item in status.missing)
            diagnostics.emit("MODEL_DOWNLOAD_STARTED", "Downloading missing checkpoint files.",
                             total_bytes=total, model_version=status.model.version, **context)
            _check_canceled(cancel)
            target, parent = resolve_folder(root, allow_missing=True)
            if target != root.absolute():
                raise OSError("The configured model folder changed. Reopen Settings and confirm its location.")
            root_id = create_directory_chain(target, parent, file_identity(parent.stat()))
            staged = []
            received = 0
            with ExitStack() as cleanup:
                for item in status.missing:
                    _check_canceled(cancel)
                    path = target / item.relative_path
                    context["model_path"] = path
                    folder_id = create_directory_chain(path.parent, target, root_id)
                    progress(TransferProgress(path.name, received, total))
                    with NamedTemporaryFile(dir=path.parent, prefix=".auto-retouch-", suffix=".part",
                                            delete=False) as stream:
                        temporary = Path(stream.name)
                        cleanup.callback(temporary.unlink, missing_ok=True)
                        self._transfer(item, stream, received, total, progress, cancel)
                    received += item.size_bytes
                    staged.append((temporary, path, folder_id))
                _check_canceled(cancel)
                for temporary, path, folder_id in staged:
                    if path.parent.resolve(strict=True) != path.parent or file_identity(path.parent.stat()) != folder_id:
                        raise OSError("Model folder changed during download.")
                    # Windows rename refuses an occupied target, including an independently installed file.
                    temporary.rename(path)
            checked = self.inspect(ref)
            if checked.issues:
                raise RetouchingError("MODEL_DOWNLOAD_INVALID", checked.issues[0].message)
            diagnostics.emit("MODEL_DOWNLOAD_VERIFIED", "Installed and verified the requested files.",
                             total_bytes=total, **context)
            return checked
        except Exception as exc:
            code = exc.code if isinstance(exc, RetouchingError) else "MODEL_DOWNLOAD_FAILED"
            message = (str(exc) if isinstance(exc, RetouchingError) else
                       "Download failed. Check the connection, available disk space and model folder permissions. "
                       "Retry or install the files from the publisher.")
            canceled = code == "MODEL_DOWNLOAD_CANCELED"
            diagnostics.emit(code, message, level="INFO" if canceled else "ERROR",
                             exc_info=not canceled, **context)
            if isinstance(exc, RetouchingError):
                raise
            raise RetouchingError(code, message) from exc

    @staticmethod
    def _transfer(item, stream, received, total, progress, cancel):
        size = 0
        digest = hashlib.sha256()
        with _publisher_stream(item.download_url) as response:
            while True:
                _check_canceled(cancel)
                chunk = response.read(256 * 1024)
                _check_canceled(cancel)
                if not chunk:
                    break
                size += len(chunk)
                if size > item.size_bytes:
                    break
                digest.update(chunk)
                stream.write(chunk)
                progress(TransferProgress(Path(item.relative_path).name, received + size, total))
        if size != item.size_bytes or digest.hexdigest() != item.sha256:
            raise RetouchingError("MODEL_DOWNLOAD_INVALID",
                f"File size or checksum mismatch for {item.relative_path}. Nothing was installed. "
                "Retry or obtain the exact version from the publisher.")
        stream.flush()
        os.fsync(stream.fileno())
