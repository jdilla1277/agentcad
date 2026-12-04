"""Deliver saved local PNG bytes to an explicit, shared client workspace.

No CAD work, host discovery, remembered destinations, or fabricated display URLs.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_IMAGE_BYTES = 128 * 1024 * 1024


class ImageDeliveryError(ValueError):
    def __init__(self, reason, message):
        self.reason = reason
        super().__init__(message)


@contextmanager
def _saved_png(file):
    path = Path(os.path.abspath(file))
    if path.suffix.lower() != '.png':
        raise ImageDeliveryError('invalid_image', 'Delivery accepts saved PNG files only.')
    # Honor the existing Inspect cache lifetime and protect a read from eviction.
    lease = nullcontext(None)
    if path.parent.name == 'inspection':
        from agentcad.inspection_cache import cache_lease
        from agentcad.project import ProjectError, resolve_project
        try:
            lease = cache_lease(path.parent.parent,
                                layout=resolve_project(start=path.parent.parent), protect=[path])
        except (ProjectError, OSError, RuntimeError, ValueError) as exc:
            raise ImageDeliveryError('image_unavailable', str(exc)) from exc
    try:
        with lease as cache:
            if cache is not None:
                cache.validate([path])
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
            if path.is_symlink():
                raise ImageDeliveryError('invalid_image', 'Image delivery cannot read a symlink.')
            fd = os.open(path, flags)
            with os.fdopen(fd, 'rb') as stream:
                before = os.fstat(stream.fileno())
                if not stat.S_ISREG(before.st_mode) or not 8 <= before.st_size <= MAX_IMAGE_BYTES:
                    raise ImageDeliveryError('invalid_image', 'Use a regular, nonempty PNG of at most 128 MiB.')
                if stream.read(8) != PNG_SIGNATURE:
                    raise ImageDeliveryError('invalid_image', 'Saved file is not a PNG image.')
                stream.seek(0)
                yield path, stream, before
                after = os.fstat(stream.fileno())
                if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise ImageDeliveryError('image_changed', 'Source image changed during delivery; request a fresh reference.')
    except ImageDeliveryError:
        raise
    except (OSError, ValueError) as exc:
        raise ImageDeliveryError('image_unavailable', str(exc)) from exc


def _read_image(file, output=None):
    digest, size = hashlib.sha256(), 0
    with _saved_png(file) as (path, stream, _before):
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            size += len(block)
            if size > MAX_IMAGE_BYTES:
                raise ImageDeliveryError('invalid_image', 'PNG exceeds the 128 MiB image delivery limit.')
            digest.update(block)
            if output is not None:
                try:
                    output.write(block)
                except OSError as exc:
                    raise ImageDeliveryError('delivery_write_failed', f'Cannot write the PNG to the supplied workspace: {exc}') from exc
    return {'source_path': str(path), 'sha256': digest.hexdigest(),
            'mime_type': 'image/png', 'total_bytes': size}


def image_reference(file):
    """Identify exact saved bytes for a later independent delivery attempt."""
    return _read_image(file)


def read_saved_png(file, sha256, *, max_bytes):
    """Read bounded, pinned saved bytes for a local UI without doing CAD work."""
    with _saved_png(file) as (_path, stream, before):
        if before.st_size > max_bytes:
            raise ImageDeliveryError('image_too_large', 'Saved PNG exceeds the viewer limit.')
        data = stream.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ImageDeliveryError('image_too_large', 'Saved PNG exceeds the viewer limit.')
        if hashlib.sha256(data).hexdigest() != sha256:
            raise ImageDeliveryError('image_hash_mismatch', 'Saved PNG changed before display preparation; no replacement image was used.')
    return data


def _workspace(delivery_dir):
    if not isinstance(delivery_dir, str) or not delivery_dir or not Path(delivery_dir).is_absolute():
        raise ImageDeliveryError('invalid_delivery_dir', 'delivery_dir must be the current client-supplied absolute workspace directory.')
    directory = Path(delivery_dir)
    if not directory.is_dir():
        raise ImageDeliveryError('delivery_dir_unavailable', 'The delivery directory does not exist on this server filesystem. Supply an existing shared workspace directory.')
    return directory


def validate_delivery_dir(delivery_dir):
    """Validate the explicit destination without creating or remembering one."""
    try:
        return _workspace(delivery_dir)
    except (OSError, ValueError) as exc:
        if isinstance(exc, ImageDeliveryError):
            raise
        raise ImageDeliveryError('invalid_delivery_dir', str(exc)) from exc


def deliver_png(file, sha256, delivery_dir):
    """Copy exact pinned bytes atomically; retrying never renders or overwrites.

    A content-addressed output is reused only after verifying its bytes. The
    source may be missing/changed/evicted on a later retry: fail explicitly.
    """
    if not isinstance(sha256, str) or not re.fullmatch(r'[0-9a-f]{64}', sha256):
        raise ImageDeliveryError('invalid_image_hash', 'sha256 must be the saved image\'s 64-character SHA-256.')
    directory = validate_delivery_dir(delivery_dir)
    target = directory / f'agentcad-{sha256}.png'
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix='.agentcad-image-', suffix='.tmp', delete=False) as output:
            temporary = Path(output.name)
            reference = _read_image(file, output)
            if reference['sha256'] != sha256:
                raise ImageDeliveryError('image_hash_mismatch', 'Source image hash changed; no replacement bytes were delivered. Use the original saved image and hash.')
            output.flush()
            os.fsync(output.fileno())
        status = 'copied'
        try:
            # Same-directory hard-link publication is atomic and cannot replace
            # an existing path. Always remove the temporary name afterwards.
            os.link(temporary, target)
        except FileExistsError:
            try:
                existing = image_reference(target)
            except ImageDeliveryError as exc:
                raise ImageDeliveryError('delivery_conflict', 'The existing destination is not the expected regular PNG; it was left unchanged.') from exc
            if existing['sha256'] != sha256:
                raise ImageDeliveryError('delivery_conflict', 'The existing destination has different bytes; it was left unchanged.')
            status = 'reused'
        return {**reference, 'delivered_path': str(target), 'status': status}
    except ImageDeliveryError:
        raise
    except OSError as exc:
        raise ImageDeliveryError('delivery_write_failed', f'Cannot publish the PNG in the supplied workspace: {exc}') from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
