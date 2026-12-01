import numpy as np
import pymupdf
import pytest

from app.core.pdfutil import NRect


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_fragment_fast_save_on_cropped_page(win, tmp_path, rotation):
    source, target, out = (tmp_path / name for name in ("Объект.pdf", "Обрезанный.pdf", "Копия.pdf"))
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=200)
        page.draw_rect(page.rect, color=None, fill=(.9, 0, 0))
        doc.save(source)
    with pymupdf.open() as doc:
        page = doc.new_page(width=600, height=840)
        page.set_cropbox(pymupdf.Rect(120, 200, 520, 700))
        page.set_rotation(rotation)
        doc.save(target)
    before = target.read_bytes()
    f = win.fragment
    win.show_screen(f)
    f.open_src(str(source))
    f.open_dst(str(target))
    f.cb_mode.setCurrentIndex(f.cb_mode.findData("blue"))
    f.view_src.set_nrect(NRect(.1, .1, .5, .5))
    f.save(str(out))
    assert not out.exists()
    assert "прозрачный" in win.toasts_seen[-1][1]
    f.cb_mode.setCurrentIndex(f.cb_mode.findData("none"))
    pos = NRect(.1, .12, .25, .24)
    f.view_dst.set_nrect(pos, emit=True)
    f.save(str(out))
    assert target.read_bytes() == before
    with pymupdf.open(out) as doc:
        page = doc[0]
        assert page.rotation == rotation
        pix = page.get_pixmap()
        arr = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
        x0, y0, x1, y1 = pos.to_pixels(pix.width, pix.height)
        assert np.all(arr[y0+1:y1-1, x0+1:x1-1, 1] < 30)
