from pathlib import Path
import sys

import pytest

from backend.config import Settings
from backend.storage import CosStorage, LocalStorage


def test_local_storage_round_trips_objects_and_rejects_traversal(
    tmp_path: Path,
) -> None:
    storage = LocalStorage(tmp_path / "objects")
    storage.put("jobs/a/pages/001.png", b"image-bytes")
    assert storage.read("jobs/a/pages/001.png") == b"image-bytes"
    with storage.open("jobs/a/pages/001.png") as stream:
        assert stream.read() == b"image-bytes"
    assert storage.local_path("jobs/a/pages/001.png").is_file()
    with pytest.raises(ValueError):
        storage.put("../outside.txt", b"unsafe")


def test_local_storage_resolves_symlinks_inside_its_root(tmp_path: Path) -> None:
    root = tmp_path / "objects"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "escape").symlink_to(outside, target_is_directory=True)
    storage = LocalStorage(root)
    with pytest.raises(ValueError):
        storage.put("escape/file.txt", b"unsafe")


def test_cos_adapter_loads_sdk_without_crcmod(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delitem(sys.modules, "crcmod", raising=False)
    settings = Settings.from_env(
        {
            "STORAGE_PROVIDER": "cos",
            "COS_REGION": "ap-test-1",
            "COS_BUCKET": "test-bucket-1250000000",
            "COS_SECRET_ID": "test-secret-id",
            "COS_SECRET_KEY": "test-secret-key",
            "DATA_DIR": str(tmp_path),
        },
        tmp_path / "missing.env",
    )
    storage = CosStorage(settings)
    assert storage.provider == "cos"
    assert "crcmod" not in sys.modules
