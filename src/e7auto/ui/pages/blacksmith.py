"""Settings page for a continuous blacksmith run."""
from PySide6.QtWidgets import QLabel

from .feature import _FeaturePage
from ..widgets import _use_smooth_text


class _BlacksmithFeaturePage(_FeaturePage):
    def __init__(self, parent=None):
        super().__init__("铁匠之路", "blacksmithFeaturePage", parent)
        requirement = QLabel("需要手动升级至12级解锁自动锻造后才能使用。")
        requirement.setWordWrap(True)
        _use_smooth_text(requirement)
        self.settings.addWidget(requirement)
        self.add_start_button("blacksmithStartButton")

    def limit_value(self) -> int:
        return 0
