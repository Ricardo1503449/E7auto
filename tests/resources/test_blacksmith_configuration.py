"""Validate the feature's portable catalog and shared dependency boundary."""
import shutil

import pytest

from e7auto.configuration.daily_reset import DAILY_RESET_KEYS
from e7auto.configuration.loader import load_config
from e7auto.configuration.models import ConfigError
from e7auto.configuration.schema import COMMON_TEMPLATE_KEYS
from e7auto.features.blacksmith.configuration import (
    CHALLENGE_TEMPLATES, SCENE_KEYS, SKILL_TEMPLATES, TEMPLATE_PREFIX, with_blacksmith_config,
)
from e7auto.resources.templates import TemplateRepository
from tests.helpers.paths import ROOT


@pytest.fixture
def installation(tmp_path):
    assets = tmp_path / "assets" / "templates"
    shutil.copytree(ROOT / "assets/templates/common", assets / "common")
    shutil.copytree(ROOT / "assets/templates/blacksmith", assets / "blacksmith")
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config_path = config_dir / "internal.yaml"
    shutil.copyfile(ROOT / "config/internal.yaml", config_path)
    return config_path, assets


def test_blacksmith_loads_its_own_and_only_required_shared_assets(installation):
    config_path, assets = installation
    shop = assets / "shop"
    shop.mkdir()
    (shop / "manifest.json").write_text("invalid", encoding="utf-8")
    config = with_blacksmith_config(load_config(config_path, template_profile="blacksmith"))
    assert set(config.template_paths) == COMMON_TEMPLATE_KEYS | DAILY_RESET_KEYS | {
        TEMPLATE_PREFIX + key for key in SCENE_KEYS.union(SKILL_TEMPLATES.values(), CHALLENGE_TEMPLATES.values())
    }
    assert config.fever_retry_ms == 3000
    assert (config.reward_click_interval_ms, config.reward_clear_ms) == (1500, 5000)
    border = config.scenes["quest_reward_ready"]
    assert (border.threshold, border.structure_threshold) == (0.985, 0.80)
    assert config.skills is not None and config.skills.no_arrow_ms == 5000
    assert config.skills.swipe_after_ms == 1000
    assert config.skills.submit_interval_ms == 1500
    assert config.storage_count.sell_at == 40
    assert config.sale_result_timeout_ms == 10000
    assert config.timing.purchase_result_timeout_ms == 5000
    templates = TemplateRepository(config)
    assert templates.get("blacksmith:progress_changed").image.size
    assert templates.get("date_change_close").image.size
    assert "blacksmith:storage_full" not in config.template_paths
    assert "blacksmith:skill_upgrade_entry" not in config.template_paths
    assert templates.get("blacksmith:skill_upgrade_arrow").image.size
    assert templates.get("sky_stone_digit_0").image.size


@pytest.mark.parametrize("path", [
    "blacksmith/progress_changed.png", "common/daily_reset/date_change_close.png",
    "blacksmith/sell_all.png", "common/network/network_retry.png",
    "common/navigation/navigation_menu.png",
    "common/digits/sky_stone_digit_0.png",
    "blacksmith/skill_upgrade_arrow.png", "blacksmith/skill_panel_title.png",
    "blacksmith/quest_reward_ready.png",
    "blacksmith/challenge_ready.png", "blacksmith/challenge_retry.png", "blacksmith/challenge_confirm.png",
])
@pytest.mark.parametrize("failure", ["missing", "corrupt"])
def test_blacksmith_rejects_missing_or_corrupt_required_resources(installation, path, failure):
    config_path, assets = installation
    target = assets / path
    if failure == "missing":
        target.unlink()
    else:
        target.write_bytes(b"corrupt")
    with pytest.raises(ConfigError, match=target.stem):
        with_blacksmith_config(load_config(config_path, template_profile="blacksmith"))
