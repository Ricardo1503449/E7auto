# 校准与来源记录

这里保留模板来源、裁剪参数、历史验证证据和离线校准工具的用法。运行时只读取 `assets/templates/` 内的正式 PNG 和各目录的 `manifest.json`。安装包不包含本目录。

- 当前目录结构和加载范围见[模板资源组织约定](../development/TEMPLATES.md)。新增或替换模板时，先生成候选，再按[统一登记流程](../development/TEMPLATE_WORKFLOW.md)更新正式资源。
- 历史清单的 `output_path` 相对于项目的 `assets/templates/`。运行清单的 `file` 相对于所属清单目录。来源截图路径可能只在原校准机器上存在。
- 记录按 shop、penguin、platform 主题分类。`registrations` 保持固定位置和原始字节。文件名与主题的映射登记在 `scripts/project/layout.json`，工具通过 `calibration_record_path` 定位。

## 历史模板校准说明

以下记录从原模板目录说明迁入，保留当时的素材、参数和验证结果。当前识别规则以运行配置及[模板组织文档](../development/TEMPLATES.md)为准。商店图片名相对于 `shop/`，数字和网络图片分别位于 `common/digits/` 和 `common/network/`。

旧截图数字和宽零字形已退役，保留其来源说明供追溯。当前使用十个原生字体数字。历史命令 `scripts.calibration.extract_sky_stone_zero_wide_template` 已退役，以下命令在仓库根目录执行。

The inventory templates retain the exact RGB pixels and dimensions cropped from nine user-provided reference PNGs at the confirmed `2322 x 1306` physical-client scale. All nine use binary alpha masks to exclude the outer dark-gray frame and exterior background, retaining the inner frame, enclosed artwork/background, and complete quantity digits. The three target resources each have unpurchased, confirmation-dialog, and purchased-state templates. `confirm_button.png` is an additional unchanged common button anchor. Runtime uses its existing masked template-matching path for these nine assets.

`main_shop_icon.png` is extracted from the supplied dark-background main-screen reference `codex-clipboard-713efead-f496-4726-bc3a-dd851974cdc1.png`. Its RGB pixels remain exact source pixels, while a deterministic alpha mask keeps only `??` and `秘密商店`, including their adjacent neutral outlines. Foreground components are extracted within the calibrated main-shop ROI; exterior wallpaper pixels are transparent. The mask is feathered inward at its edges with a 3x3 Gaussian kernel (sigma 0.65), preserving its original nonzero support and fully transparent openings. Reproduce this reference with `extract_main_shop_icon_template --source <full-screenshot.png>`; the historical `--source-dir` mode remains available for the original cropped source.

The main-screen extractor restores enclosed pale-blue holes inside the question-mark strokes that the strict white seed can miss. This repair is limited to the question-mark region and bright, low-saturation source pixels; natural openings, caption counters, and exterior transparency are preserved.

`shop_refresh_button.png` retains the complete rounded refresh control from the supplied in-shop reference: Sky Stone icon, fixed cost `3`, and `立即更新`. Only pixels outside the rounded button silhouette are transparent.

`shop_exit_icon.png` retains both the left return arrow and `秘密商店` title from the supplied shop header. The dark header background is fully transparent and contributes no confidence.

`refresh_confirm_prompt.png` keeps only `要消耗天空石立即更新吗？`; `refresh_confirm_button.png` keeps the complete rounded blue `确认` control. Desktop margins, underlying inventory, and modal background outside those two evidence regions are transparent.

`insufficient_funds.png` keeps the `购买金币` title and its explanatory text from the third supplied insufficient-gold screenshot. All three sequence screenshots are independently cropped in memory to the exact `2322 x 1306` game client first; the first two document the trigger path and are not negative samples. The runtime searches the client-relative `(975,210,400,300)` region and terminates as `purchase_funds_insufficient` without clicking the prompt's `确认` action.

`purchased_button.png` is the shared disabled `0/1 购买` button for all three targets, approved as preview v4. Its original `331 x 98` RGB pixels are preserved; exterior background is transparent, the uneven top scanline is removed, and the four corners have antialiased alpha. After the target identity and purchase confirmation have been checked, runtime searches only around that slot's buy point, with 18 px horizontal and 16 px vertical padding at baseline scale. If the purchased item icon is missed, button matches at the anchor threshold (`0.93`) must persist for the configured stable-frame count (`3`) to confirm and count the purchase. Insufficient-funds evidence takes precedence. Inventory scanning does not use this button to infer target identity or count pre-existing purchases. `purchased_button_manifest.json` records the source and screenshot checks.

`network_connection_abnormal.png` and `network_retry.png` are alpha-masked text-only templates extracted from the second supplied network-error screenshot. The first keeps only `网络连接异常，请重新连接。`; the second keeps only `点击重试` and excludes the arrow and shop background. Their transparent pixels are ignored by the OpenCV matcher.

`insufficient_funds_live_validation_manifest.yaml` records the foreground administrator capture-only validation: five consecutive detections at confidence `0.9999991492`, unchanged client geometry, zero input, no terminal-confirm click, and no screenshot persistence.

`sky_stone_icon.png` retains the original `62 x 75` canvas and every source RGB pixel. A deterministic binary alpha mask keeps only the top-bar Sky Stone gem and adjacent `+` marker: 1,742 pixels are opaque and 2,908 background pixels are transparent. Only alpha is changed; no artwork is generated or rescaled. The supplied 1536 x 864 client screenshot now matches the icon at 0.971766915 (threshold remains 0.93) and reads balance 23,711. See the [registration and validation record](../validation/templates/TEMPLATE_WORKFLOW_VALIDATION.md#天空石补登记证据). Separate deterministic alpha-masked glyph templates cover all digits `0-9`; the original narrow `0` comes from the repeated `3900` glyphs, `4` from the full-scale gold count in the combined top-bar source and is checked against `3924`, and `6` comes from `3867`. `sky_stone_manifest.yaml` records those sources and validations. `sky_stone_digit_0_wide.png` is a second source-derived `0` variant extracted from the first zero in the supplied gold balance `11,120,980`; it matches the adjacent Sky Stone `4501` zero at `0.993266`. `sky_stone_zero_wide_manifest.yaml` records the desktop source, automatic `(44,124,2322,1306)` client crop, and component geometry. At the time of this calibration, the runtime compared both zero variants and used their best score. The icon is located in a full-width top-bar-only search band; its right-side balance parser accepts a contiguous digit run of any visible length and stops before distant header controls.

`client_calibration_manifest.yaml` records five full-window sources. Paired edge gradients first remove the title bar and desktop background, yielding exact `2322 x 1306` client crops at `(49,108)`, `(42,101)`, `(49,111)`, `(31,90)`, and `(32,125)`. The full client images are processed only in memory. The manifest stores verified entry/refresh/dialog/Sky Stone positions, OCR evidence, purchase-row geometry, and the partial config values without persisting a screenshot copy.

`overlay_position_calibration_manifest.yaml` records the historical operator-confirmed `18 px` geometry and the client-relative offset `(-252,-145)`, which is retained as the first-launch/fallback default. Current runtime dragging persists an absolute screen position separately; the historical fixed rectangle is not a current runtime placement constraint.

`manifest.yaml` records every source path, crop rectangle, output size, and channel count.

## 离线校准工具

The entry points below show their required arguments with `--help`. Supply the original images explicitly before reproducing assets; see the [input table](../development/DEVELOPMENT.md#校准工具输入). The original paths are retained for provenance.

```powershell
.\.venv\Scripts\python.exe -m scripts.calibration.crop_calibration_templates --help
.\.venv\Scripts\python.exe -m scripts.calibration.extract_main_shop_icon_template --help
.\.venv\Scripts\python.exe -m scripts.calibration.extract_shop_refresh_button_template --help
.\.venv\Scripts\python.exe -m scripts.calibration.extract_shop_exit_icon_template --help
.\.venv\Scripts\python.exe -m scripts.calibration.extract_refresh_confirm_templates --help
.\.venv\Scripts\python.exe -m scripts.calibration.extract_insufficient_funds_template --help
.\.venv\Scripts\python.exe -m scripts.calibration.extract_sky_stone_templates --help
.\.venv\Scripts\python.exe -m scripts.calibration.calibrate_client_frames --help
```

The scripts perform no generative editing. RGB values remain exact source pixels; deterministic alpha masks exclude irrelevant background, and digit shapes are normalized only in memory during recognition. These are offline calibration utilities for explicitly supplied images. Captured runtime frames are never written here or anywhere else.

## 企鹅模板

`penguin/` contains the 13 user-approved v2 controls for penguin exchange. All PNGs retain exact source RGB and binary alpha; button exteriors are transparent and reward-close contains text only. `penguin/manifest.json` records baseline 2322 x 1306 geometry and SHA-256 for runtime integrity validation. The application validates these assets only when starting penguin exchange, so shop-only runs do not depend on them. No generated artwork or live screenshot capture is used.
