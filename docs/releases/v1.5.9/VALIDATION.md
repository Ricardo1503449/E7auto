# v1.5.9 工作区审查与版本验证

2026-12-08，以 `10f5202`（v1.5.8）为基线，核对了版本收尾前的 26 个已修改文件。另有未跟踪的 `pip.ini`，内容为本机 pip 缓存位置及版本检查设置，保留在本地。本批使用补丁版本号 1.5.9。

## 复用的功能验证

本批涉及的功能实现与下列定向验证时一致。共复用 47 个通过的 pytest 用例，另列出相应的离线或脚本检查。

| 改动 | 验证范围 |
| --- | --- |
| 后台更新重新校验 | 7 项通过。用 Qt 设置开关和真实校验线程验证了在取消线程退出前、退出后重新开启的两种时序。测试安装包只下载一次，重新校验后恢复待安装记录，自动准备期间安装器启动次数为零。 |
| 卡厄思入口 | 3 项通过。用例按生产配置的 10 秒时限检查首次无效后重试、第二次仍无效后停止，以及战斗页在超时复核阶段出现时只点击一次入口。 |
| 后台滚动验证工具 | 5 项通过。模拟窗口上运行默认命令，确认六次滚轮之间各等待 10 毫秒，默认观测窗口为 2000 毫秒。覆盖显式无效参数及延长观测。另核对了 PowerShell 的四种参数转发组合。 |
| 正常取帧及拖动的网络识别 | 22 项通过。使用基准录屏裁片及两种缩放尺寸，正常无提示画面的网络模板匹配从 10 次降为 9 次。恢复期间仍完整检查三个信号，覆盖重试文字残留、清除窗口、拖动释放顺序及缓存冷热结果。 |
| 上报队列及活跃库 | 10 项通过。覆盖两种查询顺序、轮换、回执与退避、跨连接读已提交记录、库文件替换及初始化重试。SQL 跟踪中，已初始化的本机活跃库在空队列、有待传记录及已确认三种状态下，每次到期检查均只执行一条 SELECT，写事务为零。 |

秘密商店库存扫描的旧版与新版时限已经用模拟时钟对照过。列表在 3.4 秒就绪时，原 3 秒上限会超时，新配置在 3.6 秒完成稳定确认。列表到 5.1 秒才就绪时仍按 5 秒上限停止。

## 本轮实际验证

- 离线刷新项目在 `.venv` 内的 editable 版本元数据。发布预检通过。3 个既有版本用例通过，分别覆盖源码、项目和文档版本一致性，源码自检返回版本，以及本地项目版本和锁定依赖的精确核对。
- 独立验证底部最后一件商品购买成功后需要重新确认商店控件的分支。使用运行配置和模拟窗口，控件在 3.4 秒出现时，3.6 秒完成确认。在 5.1 秒出现的情形下，5 秒超时。两种情况的购买计数均为 1，收尾期间额外输入均为 0。
- 工作区布局和差异格式检查通过。7 笔提交候选覆盖 33 个已跟踪文件和本版本新增的验证文档。安装验收结束后，566 个构建输入的文件内容和 Git 对象摘要均与构建快照一致。

## 安装包与验收

本次使用 Nuitka 4.1.3、GCC 15.2.0 和 Inno Setup 6.7.3 构建，程序 Windows 文件及产品版本设为 `1.5.9.0`。与 v1.5.8 的已验收快照相比，566 个构建输入的路径相同，其中 13 个文件内容变化。模板和原生依赖沿用上一版。

封存的安装文件清单有 461 项。秘密商店运行配置和随包使用说明的 SHA-256 均与本次源码一致。`E7auto_v1.5.9_Setup_x64.exe` 为 87,705,966 字节，已独立核对安装包与封存记录中的摘要。本地构建及验收证据目录为 `artifacts/releases/v1.5.9/20261208-215236-installer-bf195228/`。

验收工具按版本和输入变化选择完整模式。在本机 Windows 11 x64（10.0.22631）实际执行 14 项安装生命周期检查，全部通过。中文空格路径安装和同版本覆盖后都逐文件核对了安装内容，编译版两次自检均报告版本 1.5.9，WGC 导入、更新安装身份、更新签名及统计运行环境检查通过。运行中安装和卸载保护、两种桌面快捷方式选择、覆盖保留数据、清理停用文件、卸载保留无关文件及环境变量一致性均通过。

测试副本已卸载。再次核对确认卸载登记、通知身份和测试快捷方式均已移除。本次编译及验收中间目录已清理，`dist/` 中保留本次验收通过的 v1.5.9 标准安装包。最终 EXE 的字节数和 SHA-256 与封存及验收记录一致。

## 验证边界

本机执行了真实安装、同版本覆盖和卸载。游戏识别的功能证据来自既有录屏、缩放样本及模拟流程。本次未执行真实游戏操作、经正式更新清单的跨版本应用内升级、干净虚拟机或其他 Windows 版本验收。

## 拟提交顺序与文件范围

1. **后台更新重新校验**。`src/e7auto/ui/auto_updates.py`、`src/e7auto/ui/update_install.py`、`tests/ui/test_auto_updates.py`、`docs/development/UPDATE_DELIVERY.md`，以及随包使用说明的自动下载段落。
2. **商店库存扫描时限**。`config/internal.yaml` 的 `timing.scan_timeout_ms`、`docs/design/BEHAVIOR.md`，以及 `docs/development/CALIBRATION.md`、`docs/development/RELEASE_CHECKLIST.md` 和随包使用说明的商品扫描段落。
3. **卡厄思入口超时用例**。`tests/automation/test_chaos_entry.py`，以及 `docs/design/ARCHITECTURE.md`、校准指南和发布检查清单的共用入口时限段落。
4. **后台滚动验证工具**。`scripts/validation/validate_background_mode.py`、`scripts/validation/run-admin-background-validation.ps1`、`tests/scripts/validation/test_background_validation.py`、`docs/validation/platform/BACKGROUND_VALIDATION.md`，以及校准指南和发布检查清单的滚动段落。
5. **正常取帧的网络识别**。`src/e7auto/core/ports.py`、`src/e7auto/vision/network.py`、`src/e7auto/runtime/context.py`、`src/e7auto/runtime/network.py`、`src/e7auto/runtime/guarded_input.py`、`tests/helpers/network.py`、`tests/vision/test_network.py`、`tests/automation/test_network.py`，以及架构文档的网络识别段落。
6. **后台上报的队列查询**。`src/e7auto/ui/shop_reporting.py`、`src/e7auto/logging/usage_queue.py`、`tests/ui/test_shop_reporting.py`、`tests/logging/test_usage_queue.py` 及 `docs/design/SHOP_STATISTICS.md`。
7. **版本收尾**。`pyproject.toml`、`src/e7auto/__init__.py`、`README.md`、`CHANGELOG.md`、`docs/user/使用说明.md` 的版本和包名、`docs/README.md` 及本记录。
