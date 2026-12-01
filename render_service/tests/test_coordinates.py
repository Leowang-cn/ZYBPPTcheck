from render_service.pptx_render import emu_bbox


def test_emu_scaled_to_output_pixels():
    assert emu_bbox(100, 50, 400, 200, 1000, 500, 1920, 960) == [192, 96, 960, 480]
