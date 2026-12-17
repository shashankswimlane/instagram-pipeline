"""GET /uploads/{filename} may only serve files that are inside uploads/."""
import asyncio

import pytest
from fastapi import HTTPException

import main
from config import UPLOADS_DIR


def _serve(name):
    return asyncio.run(main.serve_uploaded_video(name))


@pytest.mark.parametrize("name", ["..\\.env", "..\\main.py", "..%5Cmain.py", "../main.py", "..", ".", ""])
def test_paths_outside_uploads_are_not_served(name):
    with pytest.raises(HTTPException) as err:
        _serve(name)
    assert err.value.status_code == 404


def test_a_real_upload_is_still_served(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "UPLOADS_DIR", tmp_path)
    (tmp_path / "clip.mp4").write_bytes(b"\x00\x00")
    resp = _serve("clip.mp4")
    assert str(resp.path).endswith("clip.mp4")
