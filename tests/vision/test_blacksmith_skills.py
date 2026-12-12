"""The leftmost affordable skill can occupy a different slot on each frame."""
import cv2
import numpy as np
import pytest

from e7auto.configuration.loader import load_config
from e7auto.core.types import ClientPoint, Point, Size
from e7auto.features.blacksmith.configuration import with_blacksmith_config
from e7auto.features.blacksmith.vision import BlacksmithVision
from e7auto.resources.templates import TemplateRepository
from e7auto.vision.frames import CoordinateTransform, adapt_frame
from tests.helpers.paths import ROOT


@pytest.mark.parametrize("size", [Size(2322, 1306), Size(1536, 864)], ids=["baseline", "scaled"])
def test_unaffordable_first_card_selects_the_leftmost_visible_upgrade_button(size):
    config = with_blacksmith_config(load_config(ROOT / "config/internal.yaml", template_profile="blacksmith"))
    templates = TemplateRepository(config)
    vision = BlacksmithVision(config, templates)
    arrow = templates.get("blacksmith:skill_upgrade_arrow").image
    height, width = arrow.shape[:2]
    transform = CoordinateTransform(config.baseline_client_size, size)
    client = np.zeros((1306, 2322, 3), dtype=np.uint8)

    # Both the second and fifth buttons are affordable. The second arrow then disappears.
    for x in (786, 2010):
        left = x - width // 2
        client[1100:1100 + height, left:left + width] = arrow
    for expected in (Point(677, 1141), Point(1901, 1141)):
        frame = client if transform.is_identity else cv2.resize(client, (size.width, size.height), interpolation=cv2.INTER_AREA)
        hit = vision.skill_control(adapt_frame(frame, transform), "card_arrow")
        assert hit is not None and isinstance(hit.anchor, ClientPoint)
        assert hit.anchor == transform.point(expected)
        client[:, :1000] = 0
