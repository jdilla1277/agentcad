"""Copy integrity and independent retries for chat workspace PNG delivery."""
import base64
import hashlib
from pathlib import Path

import pytest

from agentcad.image_delivery import ImageDeliveryError, deliver_png, image_reference

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')


@pytest.fixture
def saved_png(tmp_path):
    p = tmp_path / 'project with spaces' / 'highlight.png'
    p.parent.mkdir()
    p.write_bytes(PNG)
    return p


def test_delivery_retries_same_bytes_and_follows_each_chat_workspace(saved_png, tmp_path):
    digest = hashlib.sha256(PNG).hexdigest()
    one, two = tmp_path / 'chat one', tmp_path / 'chat two'
    one.mkdir(); two.mkdir()
    original = saved_png.stat().st_mtime_ns
    copied = deliver_png(saved_png, digest, str(one))
    assert copied['status'] == 'copied'
    assert Path(copied['delivered_path']).read_bytes() == PNG
    stamp = Path(copied['delivered_path']).stat().st_mtime_ns
    retried = deliver_png(saved_png, digest, str(one))
    assert retried['status'] == 'reused'
    assert Path(retried['delivered_path']).stat().st_mtime_ns == stamp
    other = deliver_png(saved_png, digest, str(two))
    assert Path(other['delivered_path']).parent == two
    assert other['sha256'] == digest == copied['sha256']
    assert saved_png.stat().st_mtime_ns == original


@pytest.mark.parametrize('destination', ['relative/path', '', 'sandbox:/mnt/data'])
def test_destination_must_be_explicit_absolute_directory(saved_png, destination):
    with pytest.raises(ImageDeliveryError, match='absolute'):
        deliver_png(saved_png, hashlib.sha256(PNG).hexdigest(), destination)


def test_missing_workspace_does_not_get_silently_created(saved_png, tmp_path):
    missing = tmp_path / 'not the chat workspace'
    with pytest.raises(ImageDeliveryError):
        deliver_png(saved_png, hashlib.sha256(PNG).hexdigest(), str(missing))
    assert not missing.exists()


def test_changed_source_is_not_delivered_or_rerendered(saved_png, tmp_path):
    workspace = tmp_path / 'chat'; workspace.mkdir()
    digest = hashlib.sha256(PNG).hexdigest()
    saved_png.write_bytes(PNG + b'changed')
    with pytest.raises(ImageDeliveryError, match='hash'):
        deliver_png(saved_png, digest, str(workspace))
    assert list(workspace.iterdir()) == []


def test_missing_source_fails_without_regeneration(saved_png, tmp_path):
    saved_png.unlink()
    workspace = tmp_path / 'chat'; workspace.mkdir()
    with pytest.raises(ImageDeliveryError):
        deliver_png(saved_png, hashlib.sha256(PNG).hexdigest(), str(workspace))
    assert not saved_png.exists()


def test_occupied_destination_is_not_overwritten(saved_png, tmp_path):
    workspace = tmp_path / 'chat'; workspace.mkdir()
    receipt = deliver_png(saved_png, hashlib.sha256(PNG).hexdigest(), str(workspace))
    output = Path(receipt['delivered_path']); output.write_bytes(b'unrelated bytes')
    with pytest.raises(ImageDeliveryError, match='existing'):
        deliver_png(saved_png, receipt['sha256'], str(workspace))
    assert output.read_bytes() == b'unrelated bytes'


def test_output_symlink_is_never_followed(saved_png, tmp_path):
    workspace = tmp_path / 'chat'; workspace.mkdir()
    receipt = deliver_png(saved_png, hashlib.sha256(PNG).hexdigest(), str(workspace))
    output = Path(receipt['delivered_path']); output.unlink()
    outside = tmp_path / 'unrelated'; outside.write_bytes(PNG)
    output.symlink_to(outside)
    with pytest.raises(ImageDeliveryError):
        deliver_png(saved_png, receipt['sha256'], str(workspace))
    assert outside.read_bytes() == PNG


def test_non_png_is_not_a_deliverable(saved_png):
    saved_png.write_bytes(b'private text, not an image')
    with pytest.raises(ImageDeliveryError):
        image_reference(saved_png)


def test_reference_exposes_exact_saved_bytes(saved_png):
    ref = image_reference(saved_png)
    assert ref == {'source_path': str(saved_png), 'sha256': hashlib.sha256(PNG).hexdigest(),
                   'mime_type': 'image/png', 'total_bytes': len(PNG)}


def test_hash_is_required_and_well_formed(saved_png, tmp_path):
    for bad in ['', 'abc', 'G' * 64]:
        with pytest.raises(ImageDeliveryError):
            deliver_png(saved_png, bad, str(tmp_path))


def test_write_failure_leaves_no_published_or_partial_file(saved_png, tmp_path, monkeypatch):
    import os
    workspace = tmp_path / 'chat'; workspace.mkdir()
    def denied(*args, **kwargs):
        raise PermissionError('workspace denied publication')
    monkeypatch.setattr(os, 'link', denied)
    with pytest.raises(ImageDeliveryError) as error:
        deliver_png(saved_png, hashlib.sha256(PNG).hexdigest(), str(workspace))
    assert error.value.reason == 'delivery_write_failed'
    assert list(workspace.iterdir()) == []


def test_source_project_config_error_is_a_structured_delivery_error(tmp_path):
    project = tmp_path / 'source'; (project / 'inspection').mkdir(parents=True)
    source = project / 'inspection' / 'saved.png'; source.write_bytes(PNG)
    (project / 'agentcad.toml').write_text('build_dir = 123\n')
    workspace = tmp_path / 'chat'; workspace.mkdir()
    with pytest.raises(ImageDeliveryError) as error:
        deliver_png(source, hashlib.sha256(PNG).hexdigest(), str(workspace))
    assert error.value.reason == 'image_unavailable'
    assert list(workspace.iterdir()) == []
