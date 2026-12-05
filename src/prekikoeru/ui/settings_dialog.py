from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from prekikoeru.core.config import (
    AppConfig,
    ConfigError,
    DeletionConfig,
    ExtractionConfig,
    FilterRule,
    FiltersConfig,
    MetadataConfig,
    PathsConfig,
    RenamingConfig,
    StegoConfig,
    ThresholdsConfig,
    TimeoutConfig,
    UiConfig,
    default_config,
    load_config,
    resolve_paths,
    save_config,
    validate_config,
)
from prekikoeru.core.preview import filter_error, match_filter, preview_rename
from prekikoeru.core.paths import writable_error


class FilterRulesWidget(QWidget):
    """过滤规则表：启用 / 正则 / 说明。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QHeaderView

        self.table = QTableWidget(0, 3, self)
        self.table.setHorizontalHeaderLabels(["启用", "正则", "说明"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 50)
        self.table.setColumnWidth(2, 160)
        add_button = QPushButton("添加规则", self)
        remove_button = QPushButton("删除选中", self)
        add_button.clicked.connect(self.add_rule)
        remove_button.clicked.connect(self.remove_selected)
        buttons = QHBoxLayout()
        buttons.addWidget(add_button)
        buttons.addWidget(remove_button)
        buttons.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.table)
        layout.addLayout(buttons)

    def add_rule(self, pattern: str = "") -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        enabled = QTableWidgetItem()
        enabled.setFlags(
            Qt.ItemFlag.ItemIsUserCheckable
            | Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
        )
        enabled.setCheckState(Qt.CheckState.Checked)
        self.table.setItem(row, 0, enabled)
        self.table.setItem(row, 1, QTableWidgetItem(pattern))
        self.table.setItem(row, 2, QTableWidgetItem(""))

    def remove_selected(self) -> None:
        rows = sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True)
        for row in rows:
            self.table.removeRow(row)

    def set_rules(self, rules: List[FilterRule]) -> None:
        self.table.setRowCount(0)
        for rule in rules:
            row = self.table.rowCount()
            self.table.insertRow(row)
            enabled = QTableWidgetItem()
            enabled.setFlags(
                Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
            )
            enabled.setCheckState(
                Qt.CheckState.Checked if rule.enabled else Qt.CheckState.Unchecked
            )
            self.table.setItem(row, 0, enabled)
            self.table.setItem(row, 1, QTableWidgetItem(rule.pattern))
            self.table.setItem(row, 2, QTableWidgetItem(rule.description))

    def rules(self) -> List[FilterRule]:
        result: List[FilterRule] = []
        for row in range(self.table.rowCount()):
            enabled_item = self.table.item(row, 0)
            pattern = (self.table.item(row, 1).text() if self.table.item(row, 1) else "").strip()
            description = (self.table.item(row, 2).text() if self.table.item(row, 2) else "").strip()
            if not pattern and not description:
                continue
            result.append(
                FilterRule(
                    enabled=bool(enabled_item and enabled_item.checkState() == Qt.CheckState.Checked),
                    pattern=pattern,
                    description=description,
                )
            )
        return result


class SettingsDialog(QDialog):
    def __init__(self, config: AppConfig, config_path: Path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.resize(760, 620)
        self.config_path = Path(config_path)
        self.config = copy.deepcopy(config)
        self.saved_config: Optional[AppConfig] = None
        self._build_ui()
        self._load_config(self.config)

    # ---- UI ------------------------------------------------------------
    def _build_ui(self) -> None:
        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._build_basic_tab(), "基本")
        self.tabs.addTab(self._build_extract_tab(), "解压")
        self.tabs.addTab(self._build_filter_tab(), "过滤")
        self.tabs.addTab(self._build_rename_tab(), "重命名")
        self.tabs.addTab(self._build_network_tab(), "网络")
        self.tabs.addTab(self._build_advanced_tab(), "高级")
        self._apply_tooltips()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)

        reset_button = QPushButton("恢复默认", self)
        reset_button.clicked.connect(self.reset_defaults)
        import_button = QPushButton("导入…", self)
        import_button.clicked.connect(self.import_config)
        export_button = QPushButton("导出…", self)
        export_button.clicked.connect(self.export_config)
        check_button = QPushButton("校验", self)
        check_button.clicked.connect(self.check_config)

        extra = QHBoxLayout()
        extra.addWidget(reset_button)
        extra.addWidget(import_button)
        extra.addWidget(export_button)
        extra.addWidget(check_button)
        extra.addStretch(1)
        extra.addWidget(buttons)

        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        layout.addLayout(extra)

    def _page_header(self, title: str, description: str, *, accent: bool = False) -> QWidget:
        frame = QFrame(self)
        frame.setObjectName("settingsHeader")
        if accent:
            frame.setStyleSheet(
                "QFrame#settingsHeader { background:#f6f8fa; border:1px solid #d0d7de;"
                " border-left:4px solid #8250df; border-radius:4px; }"
            )
        else:
            frame.setStyleSheet(
                "QFrame#settingsHeader { background:#fafbfc; border:1px solid #eaeef2;"
                " border-left:3px solid #d0d7de; border-radius:4px; }"
            )
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(10, 5, 10, 5)
        title_label = QLabel(title, frame)
        title_label.setStyleSheet(
            "font-weight:600; color:%s;" % ("#8250df" if accent else "#24292f")
        )
        description_label = QLabel(description, frame)
        description_label.setWordWrap(True)
        description_label.setStyleSheet("color:#57606a; font-size:12px;")
        layout.addWidget(title_label)
        layout.addWidget(description_label)
        return frame

    def _apply_tooltips(self) -> None:
        tips = {
            "output_edit": "解压文件输出路径。主界面和这里是同一配置，改完立即生效。",
            "recycle_edit": "假装删除用的回收站；删除只移动到这里，移动失败不会回退硬删。",
            "deletion_combo": "逻辑删除=移到回收站；永久删除不可恢复；保留=不删任何文件。",
            "after_extract_check": "解压完成后是否自动删除原压缩包；建议先确认输出无误。",
            "after_inner_check": "合并分卷/处理内层包后是否自动删除中间产物。",
            "sevenzip_edit": "7z.exe 路径；auto 会依次探测 PATH、注册表、Program Files、程序目录 tools/7z。",
            "parallel_spin": "多进程解压并发数；按机器配置调整，13600KF + Samsung 980 推荐 6。",
            "strategy_combo": "auto 按包大小/加密自动选择；single 单进程；parallel 强制并行。",
            "encoding_combo": "压缩包内文件名编码：auto 先按系统代码页，疑似乱码再用 Shift-JIS；shift_jis 强制 932（老 ZIP 常用）。",
            "probe_timeout_spin": "7z 列目录探测的总超时。",
            "no_output_spin": "解压过程中连续无输出多久判定超时/卡死。",
            "avg_mb_spin": "压缩包内平均文件大小超过该值才启用多进程，单位 MB。",
            "ratio_spin": "压缩率低于该值才启用多进程，百分比；单包文件超过 200MB 仍会强制并行。",
            "force_parallel_spin": "单个压缩包文件总大小超过该值时强制并行，单位 MB。",
            "stego_check": "启用 mp4/mkv 隐写文件处理（实验性）。",
            "stego_ext_edit": "隐写处理扩展名，空格或逗号分隔。",
            "filter_dirs_check": "过滤规则是否也匹配目录；关闭后只匹配文件。",
            "filter_pattern_edit": "正则表达式，匹配相对路径；忽略大小写。",
            "filter_sample_edit": "用于测试的样例相对路径，例如 sub/track.wav。",
            "template_edit": "重命名模板。可用：{rjcode} {maker_id} {maker_name} {work_name} {release_date} {cv_list} {tags}。",
            "date_format_edit": "日期格式（strftime），仅在模板使用不带格式的 {release_date} 时生效。",
            "delimiter_edit": "模板中列表变量转字符串时使用的分隔符。",
            "cv_left_edit": "CV 列表左侧括号/前缀。",
            "cv_right_edit": "CV 列表右侧括号/后缀。",
            "exclude_bracketed_check": "移除作品名中【】里的促销、语言、设备等标记。",
            "fullwidth_check": "文件名非法字符转全角；关闭时直接移除。",
            "make_icon_check": "下载作品封面并设为文件夹图标；失败只记 warning，不阻断改名。",
            "remove_jpg_check": "生成图标后删除下载的 cover.jpg。",
            "tags_max_spin": "标签数量上限；0 表示不限制。",
            "scan_depth_spin": "扫描含 RJ 号作品目录的最大深度；0 只检查根目录。",
            "title_order_edit": "多语言标题优先级，逗号分隔；留空/找不到就使用原始版本，仅支持 ja_jp/zh_cn/zh_tw。",
            "rj_order_edit": "多语言 RJ 号优先级，逗号分隔；留空使用原始版本。",
            "tags_order_edit": "标签排序/替换：每行一个标签，或 原标签 => 新标签。",
            "locale_combo": "DLsite 元数据语言。",
            "proxy_edit": "system 跟随系统；none 直连；或填 http://host:port。",
            "connect_timeout_spin": "DLsite 请求连接超时。",
            "read_timeout_spin": "DLsite 请求读取超时。",
            "sleep_spin": "两次 DLsite 请求之间的最小间隔，避免触发限流。",
            "retry_spin": "失败重试次数；使用指数退避。",
            "cache_ttl_spin": "元数据缓存天数；0 表示不缓存。",
            "blacklist_edit": "黑名单扩展名，逗号或空格分隔。",
            "theme_combo": "界面主题；system 跟随系统。",
            "log_level_combo": "落盘/诊断日志级别。",
            "auto_next_check": "完成后自动继续下一批（旧版自动跳步配置的兼容项）。",
        }
        for name, text in tips.items():
            widget = getattr(self, name, None)
            if widget is not None:
                widget.setToolTip(text)
        pre_tip = "前置过滤：只用于跳过/不参与并行解压；正确性由后置过滤保证。"
        post_tip = "后置过滤：按相对路径匹配，命中后按删除策略处理。"
        self.pre_rules.setToolTip(pre_tip)
        self.pre_rules.table.setToolTip(pre_tip)
        self.post_rules.setToolTip(post_tip)
        self.post_rules.table.setToolTip(post_tip)

        tab_tips = [
            "输出目录、回收站、删除策略。",
            "7z 路径、并行、超时、隐写。",
            "前置/后置过滤规则和正则测试器。",
            "模板、语言优先级、标签规则、封面图标和实时预览。",
            "DLsite 语言、代理、限速、重试、缓存。",
            "黑名单、主题、日志、自动下一批。",
        ]
        for index, text in enumerate(tab_tips):
            self.tabs.setTabToolTip(index, text)

    def _build_basic_tab(self) -> QWidget:
        page = QWidget(self)
        outer = QVBoxLayout(page)
        outer.addWidget(
            self._page_header("基本", "输出根目录、回收站和删除策略。输出目录是解压结果的落点。")
        )
        form = QFormLayout()
        outer.addLayout(form)
        self.output_edit = QLineEdit(page)
        self.output_edit.setPlaceholderText("解压输出根目录")
        self.recycle_edit = QLineEdit(page)
        self.recycle_edit.setPlaceholderText("逻辑删除的回收站目录")
        form.addRow("输出目录", self._with_browse(self.output_edit, directory=True))
        form.addRow("回收站目录", self._with_browse(self.recycle_edit, directory=True))
        self.deletion_combo = QComboBox(page)
        self.deletion_combo.addItem("逻辑删除（移到回收站）", "recycle")
        self.deletion_combo.addItem("永久删除", "permanent")
        self.deletion_combo.addItem("保留文件", "keep")
        form.addRow("删除策略", self.deletion_combo)
        self.after_extract_check = QCheckBox("解压完成后删除原压缩包", page)
        self.after_inner_check = QCheckBox("内层包处理完成后删除", page)
        form.addRow("", self.after_extract_check)
        form.addRow("", self.after_inner_check)
        return page

    def _with_browse(self, edit: QLineEdit, *, directory: bool) -> QWidget:
        container = QWidget(self)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(edit, 1)
        button = QPushButton("浏览…", container)
        button.clicked.connect(lambda: self._browse_into(edit, directory))
        layout.addWidget(button)
        return container

    def _browse_into(self, edit: QLineEdit, directory: bool) -> None:
        if directory:
            path = QFileDialog.getExistingDirectory(self, "选择目录", edit.text() or str(Path.cwd()))
        else:
            path, _ = QFileDialog.getOpenFileName(self, "选择文件", edit.text())
        if path:
            edit.setText(path)

    def _build_extract_tab(self) -> QWidget:
        page = QWidget(self)
        outer = QVBoxLayout(page)
        outer.addWidget(
            self._page_header("解压", "7z 调用方式、并行策略、超时与隐写文件处理。")
        )
        form = QFormLayout()
        outer.addLayout(form)
        self.sevenzip_edit = QLineEdit(page)
        self.sevenzip_edit.setPlaceholderText("auto 或 7z.exe 完整路径")
        self.sevenzip_edit.setToolTip("auto：PATH → 注册表 → Program Files 依次探测")
        form.addRow("7z 路径", self._with_browse(self.sevenzip_edit, directory=False))
        self.parallel_spin = QSpinBox(page)
        self.parallel_spin.setRange(1, 32)
        form.addRow("并行解压数", self.parallel_spin)
        self.strategy_combo = QComboBox(page)
        for label, value in (("自动", "auto"), ("单进程", "single"), ("并行", "parallel")):
            self.strategy_combo.addItem(label, value)
        form.addRow("解压策略", self.strategy_combo)
        self.encoding_combo = QComboBox(page)
        for label, value in (("自动", "auto"), ("UTF-8", "utf-8"), ("Shift-JIS", "shift_jis")):
            self.encoding_combo.addItem(label, value)
        form.addRow("文件名编码", self.encoding_combo)
        self.probe_timeout_spin = QDoubleSpinBox(page)
        self.probe_timeout_spin.setRange(1, 3600)
        self.probe_timeout_spin.setSuffix(" 秒")
        form.addRow("探测超时", self.probe_timeout_spin)
        self.no_output_spin = QDoubleSpinBox(page)
        self.no_output_spin.setRange(1, 86400)
        self.no_output_spin.setSuffix(" 秒")
        form.addRow("无输出超时", self.no_output_spin)
        self.avg_mb_spin = QDoubleSpinBox(page)
        self.avg_mb_spin.setRange(0, 10000)
        self.avg_mb_spin.setSuffix(" MB")
        form.addRow("平均文件大小阈值", self.avg_mb_spin)
        self.ratio_spin = QDoubleSpinBox(page)
        self.ratio_spin.setRange(0, 1000)
        self.ratio_spin.setSuffix(" %")
        form.addRow("压缩率阈值", self.ratio_spin)
        self.force_parallel_spin = QDoubleSpinBox(page)
        self.force_parallel_spin.setRange(0, 100000)
        self.force_parallel_spin.setSuffix(" MB")
        form.addRow("强制并行大小", self.force_parallel_spin)
        self.stego_check = QCheckBox("启用隐写文件处理", page)
        form.addRow("", self.stego_check)
        self.stego_ext_edit = QLineEdit(page)
        self.stego_ext_edit.setPlaceholderText("mp4 mkv")
        form.addRow("隐写扩展名", self.stego_ext_edit)
        return page

    def _build_filter_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.addWidget(
            self._page_header(
                "过滤",
                "按相对路径匹配，忽略大小写。前置过滤只优化并行，正确性由后置过滤保证。",
            )
        )
        self.filter_dirs_check = QCheckBox("过滤规则也匹配目录", page)
        layout.addWidget(self.filter_dirs_check)
        layout.addWidget(QLabel("前置过滤（跳过/不参与并行解压）", page))
        self.pre_rules = FilterRulesWidget(page)
        layout.addWidget(self.pre_rules, 1)
        layout.addWidget(QLabel("后置过滤（正确性保证，命中后按删除策略处理）", page))
        self.post_rules = FilterRulesWidget(page)
        layout.addWidget(self.post_rules, 1)

        tester = QGroupBox("正则测试器", page)
        tester_form = QFormLayout(tester)
        self.filter_pattern_edit = QLineEdit(tester)
        self.filter_sample_edit = QLineEdit(tester)
        self.filter_sample_edit.setPlaceholderText("相对路径，如 sub/track.wav")
        self.filter_result_label = QLabel("", tester)
        self.filter_pattern_edit.textChanged.connect(self._update_filter_test)
        self.filter_sample_edit.textChanged.connect(self._update_filter_test)
        tester_form.addRow("正则", self.filter_pattern_edit)
        tester_form.addRow("样例路径", self.filter_sample_edit)
        tester_form.addRow("结果", self.filter_result_label)
        layout.addWidget(tester)
        return page

    def _build_rename_tab(self) -> QWidget:
        page = QWidget(self)
        outer = QVBoxLayout(page)
        outer.addWidget(
            self._page_header(
                "重命名",
                "只改输出文件夹名，不动压缩包内容。模板和语言优先级决定最终目录名，"
                "下方预览会实时显示结果；未知变量会在保存时被拦截。",
                accent=True,
            )
        )
        form = QFormLayout()
        outer.addLayout(form)
        self.template_edit = QLineEdit(page)
        form.addRow("模板", self.template_edit)
        self.date_format_edit = QLineEdit(page)
        self.date_format_edit.setPlaceholderText("%y%m%d")
        form.addRow("日期格式", self.date_format_edit)
        self.delimiter_edit = QLineEdit(page)
        form.addRow("分隔符", self.delimiter_edit)
        self.cv_left_edit = QLineEdit(page)
        self.cv_right_edit = QLineEdit(page)
        form.addRow("CV 左括号", self.cv_left_edit)
        form.addRow("CV 右括号", self.cv_right_edit)
        self.exclude_bracketed_check = QCheckBox("移除作品名中的【】促销/语言/设备标记", page)
        self.fullwidth_check = QCheckBox("非法字符转全角（否则移除）", page)
        self.make_icon_check = QCheckBox("下载封面并设置文件夹图标", page)
        self.remove_jpg_check = QCheckBox("生成图标后删除 cover.jpg", page)
        form.addRow("", self.exclude_bracketed_check)
        form.addRow("", self.fullwidth_check)
        form.addRow("", self.make_icon_check)
        form.addRow("", self.remove_jpg_check)
        self.tags_max_spin = QSpinBox(page)
        self.tags_max_spin.setRange(0, 100)
        form.addRow("标签数量上限", self.tags_max_spin)
        self.scan_depth_spin = QSpinBox(page)
        self.scan_depth_spin.setRange(0, 10)
        form.addRow("作品目录扫描深度", self.scan_depth_spin)
        self.title_order_edit = QLineEdit(page)
        self.title_order_edit.setPlaceholderText("ja_jp, zh_cn, zh_tw")
        form.addRow("标题语言优先级", self.title_order_edit)
        self.rj_order_edit = QLineEdit(page)
        self.rj_order_edit.setPlaceholderText("ja_jp")
        form.addRow("RJ 号语言优先级", self.rj_order_edit)
        self.tags_order_edit = QPlainTextEdit(page)
        self.tags_order_edit.setPlaceholderText("每行一个：标签  或  原标签 => 新标签")
        self.tags_order_edit.setFixedHeight(80)
        form.addRow("标签排序/替换", self.tags_order_edit)
        self.preview_label = QLabel("", page)
        self.preview_label.setWordWrap(True)
        self.preview_label.setMinimumHeight(42)
        self.preview_label.setStyleSheet(
            "background:#f6f8fa; border:1px solid #d0d7de; border-radius:4px; padding:8px;"
        )
        form.addRow("预览", self.preview_label)

        for widget in (
            self.template_edit,
            self.date_format_edit,
            self.delimiter_edit,
            self.cv_left_edit,
            self.cv_right_edit,
        ):
            widget.textChanged.connect(self._update_preview)
        for widget in (
            self.exclude_bracketed_check,
            self.fullwidth_check,
        ):
            widget.toggled.connect(self._update_preview)
        self.tags_max_spin.valueChanged.connect(self._update_preview)
        self.tags_order_edit.textChanged.connect(self._update_preview)
        return page

    def _build_network_tab(self) -> QWidget:
        page = QWidget(self)
        outer = QVBoxLayout(page)
        outer.addWidget(
            self._page_header("网络", "DLsite 元数据请求：语言、代理、超时、限速和缓存。")
        )
        form = QFormLayout()
        outer.addLayout(form)
        self.locale_combo = QComboBox(page)
        for label, value in (
            ("日语", "ja_jp"),
            ("简体中文", "zh_cn"),
            ("繁体中文", "zh_tw"),
            ("英语", "en_us"),
        ):
            self.locale_combo.addItem(label, value)
        form.addRow("元数据语言", self.locale_combo)
        self.proxy_edit = QLineEdit(page)
        self.proxy_edit.setPlaceholderText("system / none / http://host:port")
        form.addRow("代理", self.proxy_edit)
        self.connect_timeout_spin = QDoubleSpinBox(page)
        self.connect_timeout_spin.setRange(1, 300)
        self.connect_timeout_spin.setSuffix(" 秒")
        form.addRow("连接超时", self.connect_timeout_spin)
        self.read_timeout_spin = QDoubleSpinBox(page)
        self.read_timeout_spin.setRange(1, 600)
        self.read_timeout_spin.setSuffix(" 秒")
        form.addRow("读取超时", self.read_timeout_spin)
        self.sleep_spin = QDoubleSpinBox(page)
        self.sleep_spin.setRange(0, 60)
        self.sleep_spin.setSuffix(" 秒")
        form.addRow("请求最小间隔", self.sleep_spin)
        self.retry_spin = QSpinBox(page)
        self.retry_spin.setRange(0, 10)
        form.addRow("重试次数", self.retry_spin)
        self.cache_ttl_spin = QSpinBox(page)
        self.cache_ttl_spin.setRange(0, 3650)
        self.cache_ttl_spin.setSuffix(" 天")
        form.addRow("缓存有效期", self.cache_ttl_spin)
        return page

    def _build_advanced_tab(self) -> QWidget:
        page = QWidget(self)
        outer = QVBoxLayout(page)
        outer.addWidget(
            self._page_header("高级", "黑名单、主题、日志级别和批次行为。")
        )
        form = QFormLayout()
        outer.addLayout(form)
        self.blacklist_edit = QLineEdit(page)
        self.blacklist_edit.setPlaceholderText("epub, pptx")
        form.addRow("黑名单扩展名", self.blacklist_edit)
        self.theme_combo = QComboBox(page)
        for label, value in (("跟随系统", "system"), ("浅色", "light"), ("深色", "dark")):
            self.theme_combo.addItem(label, value)
        form.addRow("主题", self.theme_combo)
        self.log_level_combo = QComboBox(page)
        for value in ("debug", "info", "warning", "error"):
            self.log_level_combo.addItem(value, value)
        form.addRow("日志级别", self.log_level_combo)
        self.auto_next_check = QCheckBox("完成后自动开始下一批", page)
        form.addRow("", self.auto_next_check)
        return page

    # ---- 加载/收集 -----------------------------------------------------
    def _load_config(self, config: AppConfig) -> None:
        self.config = copy.deepcopy(config)
        resolve_paths(self.config)
        config = self.config
        self.output_edit.setText(config.paths.output)
        self.recycle_edit.setText(config.paths.recycle)
        self._set_combo(self.deletion_combo, config.deletion.mode)
        self.after_extract_check.setChecked(config.deletion.after_extract)
        self.after_inner_check.setChecked(config.deletion.after_inner)

        self.sevenzip_edit.setText(config.extraction.sevenzip_path)
        self.parallel_spin.setValue(config.extraction.max_parallel)
        self._set_combo(self.strategy_combo, config.extraction.strategy)
        self._set_combo(self.encoding_combo, config.extraction.encoding)
        self.probe_timeout_spin.setValue(config.extraction.timeout.probe_seconds)
        self.no_output_spin.setValue(config.extraction.timeout.no_output_seconds)
        self.avg_mb_spin.setValue(config.extraction.thresholds.avg_file_mb)
        self.ratio_spin.setValue(config.extraction.thresholds.compression_ratio)
        self.force_parallel_spin.setValue(config.extraction.thresholds.force_parallel_mb)
        self.stego_check.setChecked(config.extraction.stego.enabled)
        self.stego_ext_edit.setText(" ".join(config.extraction.stego.extensions))

        self.filter_dirs_check.setChecked(config.filters.filter_dirs)
        self.pre_rules.set_rules(config.filters.pre)
        self.post_rules.set_rules(config.filters.post)

        renaming = config.renaming
        self.template_edit.setText(renaming.template)
        self.date_format_edit.setText(renaming.date_format)
        self.delimiter_edit.setText(renaming.delimiter)
        self.cv_left_edit.setText(renaming.cv_left)
        self.cv_right_edit.setText(renaming.cv_right)
        self.exclude_bracketed_check.setChecked(renaming.exclude_bracketed)
        self.fullwidth_check.setChecked(renaming.fullwidth_illegal)
        self.make_icon_check.setChecked(renaming.make_icon)
        self.remove_jpg_check.setChecked(renaming.remove_jpg)
        self.tags_max_spin.setValue(renaming.tags_max)
        self.scan_depth_spin.setValue(renaming.scan_depth)
        self.title_order_edit.setText(", ".join(renaming.title_language_order))
        self.rj_order_edit.setText(", ".join(renaming.rjcode_language_order))
        self.tags_order_edit.setPlainText(self._format_tags_order(renaming.tags_order))

        meta = config.metadata
        self._set_combo(self.locale_combo, meta.locale)
        self.proxy_edit.setText(meta.proxy)
        self.connect_timeout_spin.setValue(meta.connect_timeout)
        self.read_timeout_spin.setValue(meta.read_timeout)
        self.sleep_spin.setValue(meta.sleep_interval)
        self.retry_spin.setValue(meta.retry)
        self.cache_ttl_spin.setValue(meta.cache_ttl_days)

        self.blacklist_edit.setText(", ".join(config.blacklist))
        self._set_combo(self.theme_combo, config.ui.theme)
        self._set_combo(self.log_level_combo, config.ui.log_level)
        self.auto_next_check.setChecked(config.ui.auto_next)
        self._update_preview()

    @staticmethod
    def _set_combo(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    @staticmethod
    def _format_tags_order(items) -> str:
        lines = []
        for item in items or []:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                lines.append(f"{item[0]} => {item[1]}")
            else:
                lines.append(str(item))
        return "\n".join(lines)

    @staticmethod
    def _parse_tags_order(text: str) -> list:
        result = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if "=>" in line:
                left, right = line.split("=>", 1)
                result.append([left.strip(), right.strip()])
            else:
                result.append(line)
        return result

    @staticmethod
    def _parse_list(text: str) -> List[str]:
        return [item for item in re.split(r"[,;\s]+", text or "") if item]

    def _renaming_config(self) -> RenamingConfig:
        return RenamingConfig(
            template=self.template_edit.text(),
            date_format=self.date_format_edit.text(),
            delimiter=self.delimiter_edit.text(),
            cv_left=self.cv_left_edit.text(),
            cv_right=self.cv_right_edit.text(),
            exclude_bracketed=self.exclude_bracketed_check.isChecked(),
            fullwidth_illegal=self.fullwidth_check.isChecked(),
            make_icon=self.make_icon_check.isChecked(),
            remove_jpg=self.remove_jpg_check.isChecked(),
            tags_max=self.tags_max_spin.value(),
            tags_order=self._parse_tags_order(self.tags_order_edit.toPlainText()),
            title_language_order=self._parse_list(self.title_order_edit.text()),
            rjcode_language_order=self._parse_list(self.rj_order_edit.text()),
            scan_depth=self.scan_depth_spin.value(),
        )

    def collect_config(self) -> AppConfig:
        return AppConfig(
            version=self.config.version,
            paths=PathsConfig(
                output=self.output_edit.text().strip(),
                recycle=self.recycle_edit.text().strip(),
                temp=self.config.paths.temp,
            ),
            deletion=DeletionConfig(
                mode=self.deletion_combo.currentData(),
                after_extract=self.after_extract_check.isChecked(),
                after_inner=self.after_inner_check.isChecked(),
            ),
            extraction=ExtractionConfig(
                sevenzip_path=self.sevenzip_edit.text().strip() or "auto",
                max_parallel=self.parallel_spin.value(),
                strategy=self.strategy_combo.currentData(),
                encoding=self.encoding_combo.currentData(),
                thresholds=ThresholdsConfig(
                    avg_file_mb=self.avg_mb_spin.value(),
                    compression_ratio=self.ratio_spin.value(),
                    force_parallel_mb=self.force_parallel_spin.value(),
                ),
                timeout=TimeoutConfig(
                    probe_seconds=self.probe_timeout_spin.value(),
                    no_output_seconds=self.no_output_spin.value(),
                ),
                stego=StegoConfig(
                    enabled=self.stego_check.isChecked(),
                    extensions=self._parse_list(self.stego_ext_edit.text()),
                ),
            ),
            filters=FiltersConfig(
                filter_dirs=self.filter_dirs_check.isChecked(),
                match=self.config.filters.match,
                pre=self.pre_rules.rules(),
                post=self.post_rules.rules(),
            ),
            blacklist=self._parse_list(self.blacklist_edit.text()),
            metadata=MetadataConfig(
                locale=self.locale_combo.currentData(),
                proxy=self.proxy_edit.text().strip() or "system",
                connect_timeout=self.connect_timeout_spin.value(),
                read_timeout=self.read_timeout_spin.value(),
                sleep_interval=self.sleep_spin.value(),
                retry=self.retry_spin.value(),
                cache_ttl_days=self.cache_ttl_spin.value(),
            ),
            renaming=self._renaming_config(),
            ui=UiConfig(
                theme=self.theme_combo.currentData(),
                log_level=self.log_level_combo.currentData(),
                auto_next=self.auto_next_check.isChecked(),
            ),
        )

    # ---- 预览/校验 -----------------------------------------------------
    def _update_preview(self) -> None:
        name, error = preview_rename(self._renaming_config())
        if error:
            self.preview_label.setText(f"<span style='color:#cf222e'>{error}</span>")
        else:
            self.preview_label.setText(f"<code>{name}</code>")

    def _update_filter_test(self) -> None:
        pattern = self.filter_pattern_edit.text()
        error = filter_error(pattern)
        if error:
            self.filter_result_label.setText(f"<span style='color:#cf222e'>{error}</span>")
            return
        sample = self.filter_sample_edit.text()
        if not sample:
            self.filter_result_label.setText("输入样例路径测试")
            return
        matched = match_filter(pattern, sample)
        color = "#bc4c00" if matched else "#6e7781"
        self.filter_result_label.setText(
            f"<span style='color:{color}'>{'命中' if matched else '不命中'}</span>"
        )

    def validate(self) -> List[str]:
        return validate_config(self.collect_config())

    def check_config(self) -> None:
        errors = self.validate()
        if errors:
            QMessageBox.warning(self, "配置有误", "\n".join(errors))
        else:
            QMessageBox.information(self, "配置有效", "所有字段校验通过。")

    def save(self) -> None:
        errors = self.validate()
        if errors:
            QMessageBox.warning(self, "配置有误", "\n".join(errors))
            return
        config = self.collect_config()
        output = Path(config.paths.output).expanduser()
        if not output.is_absolute():
            output = Path.cwd() / output
        writable = writable_error(output)
        if writable is not None:
            QMessageBox.warning(
                self,
                "输出目录不可写",
                f"{output}\n{writable}\n\n这个目录无法写入，解压会失败；请换一个可写目录。",
            )
            return
        try:
            save_config(config, self.config_path)
        except ConfigError as err:
            QMessageBox.critical(self, "保存失败", str(err))
            return
        self.saved_config = config
        self.accept()

    def reset_defaults(self) -> None:
        answer = QMessageBox.question(self, "恢复默认", "恢复所有设置为默认值？")
        if answer == QMessageBox.StandardButton.Yes:
            self._load_config(default_config())

    def import_config(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入配置", "", "YAML (*.yaml *.yml)")
        if not path:
            return
        try:
            loaded = load_config(Path(path))
        except ConfigError as err:
            QMessageBox.critical(self, "导入失败", str(err))
            return
        self._load_config(loaded.config)
        if loaded.warnings:
            QMessageBox.information(self, "导入完成", "\n".join(loaded.warnings))

    def export_config(self) -> None:
        errors = self.validate()
        if errors:
            QMessageBox.warning(self, "配置有误", "\n".join(errors))
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出配置", "", "YAML (*.yaml *.yml)")
        if not path:
            return
        try:
            save_config(self.collect_config(), Path(path))
        except ConfigError as err:
            QMessageBox.critical(self, "导出失败", str(err))
