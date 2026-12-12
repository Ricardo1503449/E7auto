import cv2
import numpy as np
import pytest

from e7auto.configuration.loader import load_config
from e7auto.core.types import Size
from e7auto.features.blacksmith.configuration import with_blacksmith_config
from e7auto.features.blacksmith.vision import BlacksmithVision
from e7auto.resources.templates import TemplateRepository
from e7auto.vision.frames import CoordinateTransform, adapt_frame
from tests.helpers.paths import ROOT


@pytest.mark.parametrize(("count", "count_ink"), [
    ("49", (44, 52, 65)),
    ("470", (66, 102, 254)),
], ids=["brown-nine", "orange-full"])
def test_small_client_reads_the_storage_count(count, count_ink):
    config = with_blacksmith_config(load_config(ROOT / "config/internal.yaml", template_profile="blacksmith"))
    templates = TemplateRepository(config)
    vision = BlacksmithVision(config, templates)
    baseline = config.baseline_client_size
    roi = config.storage_count.roi
    client = np.full((baseline.height, baseline.width, 3), (225, 238, 245), dtype=np.uint8)
    counter = client[roi.y:roi.bottom, roi.x:roi.right]
    ink = (44, 52, 65)

    def draw_number(number, right, color):
        for digit in reversed(number):
            mask = templates.get(f"sky_stone_digit_{digit}").mask
            ys, xs = np.nonzero(mask >= 122)
            glyph = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
            width = round(glyph.shape[1] * 33 / glyph.shape[0])
            coverage = cv2.resize(glyph, (width, 33)).astype(np.float32)[:, :, None] / 255
            target = counter[8:41, right - width:right]
            target[:] = np.rint((1 - coverage) * target + coverage * color)
            right -= width + 4

    draw_number(count, 112, count_ink)
    cv2.line(counter, (116, 46), (127, 9), ink, 3, lineType=cv2.LINE_AA)
    draw_number("470", 205, ink)

    small = Size(1152, 648)
    scaled = cv2.resize(client, (small.width, small.height), interpolation=cv2.INTER_AREA)
    view = adapt_frame(scaled, CoordinateTransform(baseline, small))
    assert vision._read_storage_count(view) == int(count)
