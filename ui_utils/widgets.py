from PySide6.QtCore import Qt, QDate, QObject, QEvent, QTimer, Signal, QRegularExpression
from PySide6.QtWidgets import (
    QComboBox, QCompleter, QLabel, QLineEdit, QCalendarWidget, QDateEdit,
    QStyledItemDelegate, QStyle, QStyleOptionViewItem,
)
from PySide6.QtGui import (
    QColor, QPainter, QTextLayout, QTextOption, QIcon,
    QRegularExpressionValidator, QStandardItemModel, QStandardItem,
)

from lib.theme import HINT_COLOR, TEXT_COLOR


def parse_recipient_names(text):
    """將多人姓名文字正規化為保序、去重的姓名清單。"""
    normalized = (text or "").replace("，", ",").replace("、", ",")
    result = []
    seen = set()
    for part in normalized.split(","):
        name = part.strip()
        if name and name not in seen:
            seen.add(name)
            result.append(name)
    return result


def format_recipient_names(names, trailing=False):
    """格式化姓名清單；畫面輸入態可選擇保留尾逗號。"""
    text = ", ".join(parse_recipient_names(",".join(names or [])))
    return f"{text}, " if trailing and text else text


class RecipientLineEditController(QObject):
    """管理多人姓名 QLineEdit 的候選清單與附加行為。"""

    def __init__(self, line_edit, personnel, alias_map=None):
        super().__init__(line_edit)
        self.line_edit = line_edit
        self.model = QStandardItemModel(line_edit)
        self._populate_model(personnel, alias_map)

        self.completer = QCompleter(self.model, line_edit)
        self.completer.setFilterMode(Qt.MatchContains)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.setCompletionMode(QCompleter.PopupCompletion)
        self.completer.setModelSorting(QCompleter.UnsortedModel)
        self.completer.popup().setStyleSheet("""
            QAbstractItemView {
                background-color: #ffffff;
                color: #1c1c1e;
                border: 1px solid #c6c6c8;
            }
            QAbstractItemView::item {
                background-color: #ffffff;
                color: #1c1c1e;
                padding: 4px 8px;
                min-height: 28px;
            }
            QAbstractItemView::item:hover { background-color: #e5e5ea; color: #1c1c1e; }
            QAbstractItemView::item:selected { background-color: #6e8fac; color: #ffffff; }
        """)

        from PySide6.QtCore import QModelIndex

        def _on_activated(index):
            if isinstance(index, QModelIndex):
                name = index.data(Qt.UserRole)
                if name:
                    cursor_position = line_edit.cursorPosition()
                    QTimer.singleShot(
                        0, lambda n=name, p=cursor_position:
                        self.add_person(n, replace_current=True,
                                        cursor_position=p))

        # 必須早於 setCompleter，避免 Qt 內部 slot 先讓 index 失效。
        self.completer.activated[QModelIndex].connect(_on_activated)
        line_edit.setCompleter(self.completer)
        line_edit.textEdited.connect(self._update_completion_prefix)

    def _populate_model(self, personnel, alias_map=None):
        self.model.clear()
        formal_names = []
        for person in personnel or []:
            name = person[1]
            formal_names.append(name)
            item = QStandardItem(name)
            item.setData(name, Qt.UserRole)
            self.model.appendRow(item)
        for name, aliases in (alias_map or {}).items():
            if name not in formal_names:
                continue
            for alias in aliases:
                alias = alias.strip()
                if alias:
                    item = QStandardItem(f"{alias} → {name}")
                    item.setData(name, Qt.UserRole)
                    self.model.appendRow(item)

    def update_personnel(self, personnel, alias_map=None):
        """原地更新候選 model，不重接 signal、不累積 controller。"""
        self._populate_model(personnel, alias_map)

    def _update_completion_prefix(self, text):
        prefix = text[:self.line_edit.cursorPosition()]
        prefix = prefix.replace("，", ",").replace("、", ",").split(",")[-1].strip()
        self.completer.setCompletionPrefix(prefix)
        if prefix:
            self.completer.complete()

    def add_person(self, name, replace_current=False, cursor_position=None):
        current = self.line_edit.text()
        normalized = current.replace("，", ",").replace("、", ",")
        clean_name = (name or "").strip()
        if replace_current:
            position = (self.line_edit.cursorPosition()
                        if cursor_position is None else cursor_position)
            parts = normalized.split(",")
            segment = normalized[:max(0, position)].count(",")
            segment = min(segment, len(parts) - 1)
            parts[segment] = clean_name
            names = parse_recipient_names(",".join(parts))
        else:
            names = parse_recipient_names(current)
        if clean_name and clean_name not in names:
            names.append(clean_name)
        # 填入時不留尾逗號後綴：選取的人員以乾淨姓名呈現，要再加人自行輸入分隔。
        self.line_edit.setText(format_recipient_names(names))
        self.line_edit.setCursorPosition(len(self.line_edit.text()))


def setupRecipientLineEdit(line_edit, personnel, alias_map=None):
    """建立並保存多人姓名輸入 controller，回傳 controller。"""
    controller = RecipientLineEditController(line_edit, personnel, alias_map)
    line_edit._recipient_controller = controller
    return controller


class RecipientCombo(QComboBox):
    """敘獎人員可編輯下拉：張開下拉瞬間快照當下欄位文字。

    選取項目時 Qt 會先把整欄換成選中文字，setupRecipientCombo 的處理器需還原
    張開當下的內容再附加姓名；快照若靠 textEdited 維護會漏掉 completer／程式填字
    （textEdited 只在使用者打字時發出），故一律以張開瞬間為準。
    可登記為 QUiLoader 自訂元件，於 .ui 內以 class=\"RecipientCombo\" 使用。
    """
    popup_snapshot = ""

    def showPopup(self):
        le = self.lineEdit()
        self.popup_snapshot = le.text() if le else ""
        super().showPopup()


def setupRecipientCombo(combo, personnel, alias_map=None):
    """把可編輯下拉接上敘獎人員候選：填人員名、掛 completer controller、
    選取下拉項＝把姓名附加到現有清單（非取代整欄）。回傳 controller。

    controller 同時掛在 combo 與其 lineEdit 上（呼叫端有的取 combo、有的取
    lineEdit）。與 RewardEditDialog 共用同一套（單一來源）。"""
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.NoInsert)
    combo.clear()
    for _sid, sname, _so in personnel:
        combo.addItem(sname)
    combo.setCurrentIndex(-1)
    le = combo.lineEdit()
    controller = setupRecipientLineEdit(le, personnel, alias_map=alias_map)
    combo._recipient_controller = controller

    def _on_picked(index):
        name = combo.itemText(index)
        le.setText(combo.popup_snapshot)   # 先還原張開下拉當下的快照
        controller.add_person(name)        # 再把選中姓名附加進去

    combo.activated.connect(_on_picked)
    return controller


def refreshRecipientComboItems(combo, personnel):
    """參照人員異動（設定頁改名／增減）時就地重填下拉項目：保留使用者已輸入
    文字、不重接 activated signal（completer 候選另由 controller.update_personnel
    更新）。"""
    le = combo.lineEdit()
    snapshot = le.text() if le else ""
    combo.blockSignals(True)
    combo.clear()
    for _sid, sname, _so in personnel:
        combo.addItem(sname)
    combo.setCurrentIndex(-1)
    if le is not None:
        le.setText(snapshot)
    combo.blockSignals(False)


def runWithBusy(parent, func, text="更新中，請稍候…", min_ms=350):
    """顯示無邊框「更新中」提示，同步執行 func（阻塞主執行緒）後自動關閉，回傳 func() 結果。

    重載在 GUI 主執行緒同步執行，事件迴圈被佔住，故先 show + repaint
    強制把提示畫出來，再跑 func；func 結束後於 finally 關閉提示。
    min_ms：最短顯示毫秒數，避免工作太快時提示一閃即逝看不到。
    """
    import time
    from PySide6.QtWidgets import QDialog, QVBoxLayout, QApplication
    dlg = QDialog(parent)
    dlg.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)
    dlg.setWindowModality(Qt.ApplicationModal)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(40, 30, 40, 30)
    lbl = QLabel(text)
    lbl.setAlignment(Qt.AlignCenter)
    lay.addWidget(lbl)
    dlg.setStyleSheet(
        "QDialog { background:#ffffff; border:1px solid #c6c6c8; border-radius:12px; }"
        "QLabel { color:#1c1c1e; font-size:15pt; font-weight:600; background:transparent; }"
    )
    dlg.adjustSize()
    if parent is not None:
        try:
            pg = parent.window().geometry()
            dlg.move(pg.center() - dlg.rect().center())
        except Exception:
            pass
    dlg.show()
    dlg.raise_()
    dlg.repaint()                  # frameless 視窗：強制立刻畫出來
    QApplication.processEvents()
    start = time.perf_counter()
    try:
        return func()
    finally:
        # 保證最短顯示時間，工作太快也能看到提示
        while (time.perf_counter() - start) * 1000 < min_ms:
            QApplication.processEvents()
            time.sleep(0.01)
        dlg.close()
        QApplication.processEvents()


def preserveScroll(table, func):
    """執行 func（重建／差異更新表格）前後保留垂直捲動位置，避免畫面跳回頂端。

    重建後 maximum 可能改變，還原值 clamp 到當下 maximum；autoResize 等
    延遲動作排在下一個事件迴圈，故還原也用 QTimer.singleShot(0) 排在其後。
    回傳 func() 的結果。
    """
    if table is None:
        return func()
    sb = table.verticalScrollBar()
    pos = sb.value() if sb else 0
    result = func()
    if sb:
        QTimer.singleShot(0, lambda b=sb, v=pos: b.setValue(min(v, b.maximum())))
    return result


# 日期框上一律停用的按鍵。上下鍵會直接調整游標所在的年／月／日，PageUp／PageDown
# 幅度更大；左右鍵雖然只是切換段落，但**切完之後接著誤觸上下鍵就會改到別的段落**，
# 而且使用者常以為自己還在別的欄位移動游標。維護者裁示：日期欄不留任何「按到就跑掉」
# 的機會，要改就打數字或用月曆翻頁挑。
#
# 2026-08-04 實際事故：某日發文日期的年份被多加一年，當天 12 筆有 8 筆寫成隔年，
# 簽收表只印得出前 4 筆；畫面上只有一個數字變動，登錄當下完全沒被發現。
_DATE_BLOCKED_KEYS = frozenset({
    Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right,
    Qt.Key_PageUp, Qt.Key_PageDown,
})


def _disableSpinButtons(date_edit):
    """關掉 QDateEdit 的上下箭頭（`buttonSymbols`）。

    ⚠️ 這不只是「拿掉兩顆小箭頭」——`calendarPopup=True` 時 Qt 會用**下拉式月曆**
    的幾何去判斷點擊落在哪個子控制項，但 spin 箭頭仍然存在，兩套座標對不起來，
    結果是**點擊輸入區的任何位置都會被當成按到 spin 箭頭而步進目前選取的段落**。
    本專案的日期格式為 yyyy-MM-dd、預設選取段落是「年」，所以症狀就是
    「點一下欄位，年份莫名 ±1」。2026-08-04 實測（300×36、offscreen）：
      - `calendarPopup=False`：只有右側箭頭區 x=288～294 會改值（正常）
      - `calendarPopup=True`：x=0～276 幾乎整條都會改值
      - 加上 `NoButtons`：完全不會改，且**月曆下拉照常開啟**
    與全域樣式無關（拿掉 `APPLE_STYLE` 重測結果相同），是 Qt 本身的行為。
    """
    if date_edit.buttonSymbols() != QDateEdit.NoButtons:
        date_edit.setButtonSymbols(QDateEdit.NoButtons)


class _DateEditInputGuard(QObject):
    """在 QApplication 層攔掉 QDateEdit（含其內部子元件）的滑鼠滾輪與方向類按鍵。

    **保留的輸入只有兩條路**：直接打數字（打完會自動跳下一段），或用月曆 popup 挑
    （popup 內的捲動與方向鍵完全不受影響）。Home／End、Backspace／Delete、Tab／Enter
    等不會改值的鍵照舊。
    """

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype == QEvent.Polish and isinstance(obj, QDateEdit):
            _disableSpinButtons(obj)      # 新建立的日期框一律關掉上下箭頭
            return False
        if etype not in (QEvent.Wheel, QEvent.KeyPress):
            return False
        if etype == QEvent.KeyPress and event.key() not in _DATE_BLOCKED_KEYS:
            return False

        current = obj
        while current is not None:
            # 月曆 popup 與其子元件必須維持原本的捲動與方向鍵選日行為。
            if isinstance(current, QCalendarWidget):
                return False
            if isinstance(current, QDateEdit):
                event.accept()
                return True
            current = current.parent()
        return False


def installDateEditInputGuard(app=None):
    """冪等安裝全域日期框輸入防護（滑鼠滾輪＋上下／PageUp／PageDown），
    回傳由 QApplication 持有的 filter。"""
    if app is None:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
    if app is None:
        raise RuntimeError("installDateEditInputGuard 需要 QApplication")

    guard = getattr(app, "_date_edit_input_guard", None)
    if guard is None:
        guard = _DateEditInputGuard(app)
        app.installEventFilter(guard)
        app._date_edit_input_guard = guard
    # 安裝前就已建立的日期框收不到 Polish，這裡補一次。
    for widget in app.allWidgets():
        if isinstance(widget, QDateEdit):
            _disableSpinButtons(widget)
    return guard


# 舊名保留：原本只擋滾輪，2026-08-04 起一併擋調整鍵。
installDateEditWheelGuard = installDateEditInputGuard


def setupDateEditToToday(date_edit):
    """QDateEdit 開啟月曆後自動捲到今天所在的月份"""

    class _EventFilter(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.Show:
                QTimer.singleShot(10, _scroll)
            return False

    def _scroll():
        cal   = date_edit.calendarWidget()
        today = QDate.currentDate()
        if cal:
            # specialValueText 有值＝刻意顯示空白的哨兵狀態（如發文結算模式
            # 反灰的陳報日期），勿自動補回今天
            if (date_edit.date() == date_edit.minimumDate()
                    and not date_edit.specialValueText()):
                date_edit.setDate(today)
                setattr(date_edit, '_jumped', True)
            cal.setCurrentPage(today.year(), today.month())

    ef = _EventFilter(date_edit)
    date_edit.installEventFilter(ef)
    date_edit._ef = ef   # 防止被 GC 回收


def setupDateEditCalendarOnly(date_edit):
    """供「可空白」QDateEdit 使用：
    欄位處於空白（date==minimumDate）時，打開月曆自動導到今天月份；
    但不填入日期、也不影響已有真實日期的欄位（打開時維持該日期月份）。
    注意：event filter 必須裝在 calendarWidget 上（其 Show 在每次彈窗開啟時觸發），
    裝在 date_edit 上只會在表單載入時觸發一次、彈窗開啟時不生效。
    """
    cal = date_edit.calendarWidget()
    if cal is None:
        return

    class _EventFilter(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.Show and \
               date_edit.date() == date_edit.minimumDate():
                today = QDate.currentDate()
                QTimer.singleShot(
                    0, lambda: cal.setCurrentPage(today.year(), today.month()))
            return False

    ef = _EventFilter(cal)
    cal.installEventFilter(ef)
    cal._calef = ef   # 防止被 GC 回收


def normalizeDateText(text):
    """把使用者輸入正規化成 `yyyy-MM-dd`（純邏輯，便於單測）。

    - 三段且皆數字（2025-1-3 / 2025-01-30）→ 補零成 2025-01-03
    - 否則抽出所有數字，剛好 8 碼 → 拆成 yyyy-MM-dd
      （容 20250130 / 2026-0125 / 2026/01/25 等混合寫法）
    - 仍無法判定 → 原樣回傳，交由 classifyNullableDate 判非法
    """
    t = (text or "").strip()
    if not t:
        return ""
    # 1) 年-月-日三段（允許單位數）→ 補零
    if "-" in t:
        parts = t.split("-")
        if len(parts) == 3 and all(p.isdigit() and p for p in parts):
            y, m, d = parts
            return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"
    # 2) 抽出所有數字，剛好 8 碼 → yyyy-MM-dd
    digits = "".join(ch for ch in t if ch.isdigit())
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return t


def classifyNullableDate(text):
    """判定可空白日期輸入的狀態（純邏輯，便於單測）。

    回傳 (status, QDate|None)：
      'empty'   空字串              → (… , None)
      'valid'   合法且能 round-trip → (… , QDate)
      'invalid' 非空但不是合法日期  → (… , None)
    """
    t = (text or "").strip()
    if not t:
        return ('empty', None)
    norm = normalizeDateText(t)
    qd = QDate.fromString(norm, "yyyy-MM-dd")
    if qd.isValid() and qd.toString("yyyy-MM-dd") == norm:
        return ('valid', qd)
    return ('invalid', None)


_DATE_ERR_CSS = "QLineEdit { border: 2px solid #d9534f; }"


class NullableDateEdit(QLineEdit):
    """可空白日期框（治本版）：底層是 QLineEdit，不再用 QDateEdit 的 minimumDate
    哨兵。因此天生支援「整格清空 → 自由手打 2025-01-30」，不會被 fixup 還原、
    也不會冒 1752/1753 殘值。

    行為：
    - **手打**：直接輸入 `yyyy-MM-dd`（或連打 8 位數字，離開時自動補分隔）。
    - **月曆**：右側箭頭圖示開 `QCalendarWidget` popup 挑日。
    - **驗證**：離開欄位（focus-out / Enter）即判定；非空但非法 → 亮紅框。
      手打過程中不嘮叨（紅框只在離開時亮、再次編輯即收）。
    - **空白**：合法的「未填」狀態（必填與否由呼叫端決定）。

    對外 API（取代舊的 .date()/.minimumDate() 慣用法）：
      getDate()  -> QDate | None    （空白或非法皆 None）
      isBlank()  -> bool            （文字為空）
      hasError() -> bool            （非空且非法）
      setDate(QDate|None)           （None/非法＝清空）
      validateNow()                 （送出前強制驗證並亮紅框）
      changed   訊號                （離開欄位／挑日／清空後發出）
    """

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._base_css = ""        # 呼叫端可注入的基底樣式（如稽核頁 12pt）
        self._cal = None           # 月曆 popup（延遲建立）
        self.setMaxLength(10)      # yyyy-MM-dd
        # 鍵盤層只放行數字與 - / 分隔符；英文字母與其他符號打不進來
        # （只擋使用者按鍵；setText/月曆挑日等程式設值不受影響）
        self.setValidator(QRegularExpressionValidator(
            QRegularExpression(r"[0-9/\-]*"), self))
        # 右側箭頭圖示：點擊開月曆
        self._cal_action = self.addAction(
            QIcon(":/arrow.svg"), QLineEdit.TrailingPosition)
        self._cal_action.triggered.connect(self._openCalendar)
        self.textEdited.connect(lambda *_: self._showError(False))   # 編輯中收紅框
        self.editingFinished.connect(self.validateNow)               # 離開即驗證
        self._applyStyle(False)

    # ── 樣式 ──────────────────────────────────────────────────
    def setBaseCss(self, css):
        """注入基底 QLineEdit 樣式（與紅框錯誤態共存，不互相洗掉）。"""
        self._base_css = css or ""
        self._applyStyle(self._error_shown())

    def _error_shown(self):
        return _DATE_ERR_CSS in (self.styleSheet() or "")

    def _applyStyle(self, error):
        border = "border: 2px solid #d9534f;" if error else ""
        self.setStyleSheet(f"QLineEdit {{ {self._base_css} {border} }}")

    def _showError(self, error):
        self._applyStyle(error)

    # ── 驗證 ──────────────────────────────────────────────────
    def validateNow(self):
        status, qd = classifyNullableDate(self.text())
        if status == 'valid':
            canon = qd.toString("yyyy-MM-dd")
            if self.text() != canon:
                self.setText(canon)   # 正規化顯示（不再觸發 editingFinished）
        self._showError(status == 'invalid')
        self.changed.emit()

    # ── 對外查詢 ──────────────────────────────────────────────
    def getDate(self):
        status, qd = classifyNullableDate(self.text())
        return qd if status == 'valid' else None

    def isBlank(self):
        return not self.text().strip()

    def hasError(self):
        return classifyNullableDate(self.text())[0] == 'invalid'

    # ── 設值 ──────────────────────────────────────────────────
    def setDate(self, qdate):
        if qdate is None or not qdate.isValid():
            self.setText("")
        else:
            self.setText(qdate.toString("yyyy-MM-dd"))
        self._showError(False)
        self.changed.emit()

    def clear(self):
        super().clear()
        self._showError(False)
        self.changed.emit()

    # ── 月曆 popup ────────────────────────────────────────────
    def _openCalendar(self):
        if self._cal is None:
            self._cal = QCalendarWidget(self)
            self._cal.setWindowFlags(Qt.Popup)
            # 不設 gridVisible：維持與其他日期欄一致的無格線外觀
            # 關掉最左側週數欄（垂直表頭）
            self._cal.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
            self._cal.clicked.connect(self._onPick)
            self._cal.activated.connect(self._onPick)
        status, qd = classifyNullableDate(self.text())
        self._cal.setSelectedDate(qd if status == 'valid' else QDate.currentDate())
        pos = self.mapToGlobal(self.rect().bottomLeft())
        self._cal.move(pos)
        self._cal.show()

    def _onPick(self, qd):
        if self._cal:
            self._cal.hide()
        self.setText(qd.toString("yyyy-MM-dd"))
        self.validateNow()


def setupNullableDateEdit(date_edit, special_text, on_blank_changed=None):
    """設定可空白日期框：填入空白提示文字（灰字 placeholder）。

    保留舊簽名以相容既有呼叫端；`on_blank_changed` 不再需要（placeholder 自帶
    灰字、紅框由元件自管），保留參數僅為相容，會被忽略。
    """
    date_edit.setPlaceholderText(special_text)


def setupFilterCombo(combo, data_list, alias_map=None):
    """
    設定 QComboBox 為可輸入即時篩選模式。
    data_list: [(id, name), ...]
    alias_map: {name: [alias, ...]} 可選；有值時 completer 額外加入「別名 → 正式名」候選。
    """
    data_list = tuple(data_list)
    combo._filter_data = data_list
    model = getattr(combo, "_filter_completion_model", None)
    if model is None:
        model = _installFilterCombo(combo)

    combo.clear()
    combo.addItem("", None)
    for id_, name in data_list:
        combo.addItem(name, id_)

    # 重載只換資料，避免每次送出都累加 model、completer 和 textEdited slot。
    model.removeRows(0, model.rowCount())
    for id_, name in data_list:
        item = QStandardItem(name)
        item.setData(id_, Qt.UserRole)
        model.appendRow(item)
    if alias_map:
        # name→id 快速查表
        _name_to_id = {name: id_ for id_, name in data_list}
        for name, aliases in alias_map.items():
            id_ = _name_to_id.get(name)
            if id_ is None:
                continue
            for alias in aliases:
                alias = alias.strip()
                if not alias:
                    continue
                item = QStandardItem(f"{alias} → {name}")
                item.setData(id_, Qt.UserRole)
                model.appendRow(item)

    # dropdown 自動展開到最長選項的寬度（含別名候選）
    fm = combo.fontMetrics()
    all_labels = [name for _, name in data_list]
    if alias_map:
        for name, aliases in alias_map.items():
            for alias in aliases:
                alias = alias.strip()
                if alias:
                    all_labels.append(f"{alias} → {name}")
    max_w = max((fm.horizontalAdvance(lbl) for lbl in all_labels), default=0)
    max_w += 48  # padding + scrollbar
    combo.view().setMinimumWidth(max(max_w, combo.minimumWidth()))



def _installFilterCombo(combo):
    combo.setInsertPolicy(QComboBox.NoInsert)
    # model 由 combo 持有，避免離開 setup 就被回收（QTW-8）。
    model = QStandardItemModel(combo)
    completer = QCompleter(model, combo)
    completer.setFilterMode(Qt.MatchContains)
    completer.setCaseSensitivity(Qt.CaseInsensitive)
    completer.setCompletionMode(QCompleter.PopupCompletion)
    completer.setModelSorting(QCompleter.UnsortedModel)

    # 選中候選（含別名筆）時，取 UserRole 的正式 id 回填 combo。
    # ⚠️ 兩個時序雷（實測踩過）：
    # 1. 打字過程 _onTextChanged 已把 combo 項目過濾成「含打字內容的正式名」，
    #    別名對應的正式名可能不在其中（打「私」選「私行拘禁 → 302妨害自由」，
    #    「302妨害自由」已被濾掉）→ 回填前必須先重建完整清單，否則 findData
    #    落空、currentData 停在 None，送出被必填驗證擋下。
    # 2. 本 connect 必須在 combo.setCompleter() **之前**：setCompleter 內部
    #    也連了 activated，若內部 slot 先跑會改動 lineEdit → completionModel
    #    重新過濾 → 傳進來的 index 已過期、data() 讀到別列的 id（實測選別名
    #    筆回填成另一案類）。先 connect 先執行，index 還有效。
    from PySide6.QtCore import QModelIndex

    def _applySelection(id_):
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("", None)
        for i2, n2 in combo._filter_data:
            combo.addItem(n2, i2)
        combo.blockSignals(False)
        idx = combo.findData(id_)
        if idx >= 0:
            combo.setCurrentIndex(idx)   # 也把 lineEdit 殘留的「別名 → 正式名」蓋回正式名

    def _onCompleterActivated(index):
        if not isinstance(index, QModelIndex):
            return
        id_ = index.data(Qt.UserRole)
        if id_ is not None:
            # singleShot 0：等 completer 把顯示字串塞進 lineEdit 後再整個蓋掉
            QTimer.singleShot(0, lambda i=id_: _applySelection(i))

    completer.activated[QModelIndex].connect(_onCompleterActivated)
    combo.setCompleter(completer)

    completer.popup().setStyleSheet("""
        QAbstractItemView {
            background-color: #ffffff;
            color: #1c1c1e;
            border: 1px solid #c6c6c8;
        }
        QAbstractItemView::item {
            background-color: #ffffff;
            color: #1c1c1e;
            padding: 4px 8px;
            min-height: 28px;
        }
        QAbstractItemView::item:hover {
            background-color: #e5e5ea;
            color: #1c1c1e;
        }
        QAbstractItemView::item:selected {
            background-color: #6e8fac;
            color: #ffffff;
        }
        QAbstractItemView::item:selected:hover {
            background-color: #5c7a9a;
            color: #ffffff;
        }
    """)

    def _onTextChanged(text):
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("", None)
        for id_, name in combo._filter_data:
            if not text or text in name:
                combo.addItem(name, id_)
        combo.setEditText(text)
        combo.blockSignals(False)

    combo.lineEdit().textEdited.connect(_onTextChanged)

    combo._filter_completion_model = model
    return model

def makeFilterCombo(data_list, alias_map=None):
    """建立可打字篩選的下拉（編輯彈窗用，與頁面同一套 setupFilterCombo）。
    首項固定為空白哨兵（data=None）；必填與否由呼叫端存檔檢查負責。"""
    combo = QComboBox()
    combo.setEditable(True)
    setupFilterCombo(combo, data_list, alias_map=alias_map)
    return combo


def checkFilterCombos(fields):
    """存檔前檢查可打字下拉，回傳「打了字卻沒選中清單項目」的欄名清單。

    fields: [(欄名, combo), ...]；None 或停用中的 combo 略過。
    讀值一律走 currentData()，沒有這道檢查時非必填欄打了「王小」會被靜默存成
    空白。打的字恰為清單某項全名時直接替使用者選中（完整打對名字但沒點候選，
    不該被當成未選）。
    """
    bad = []
    for label, combo in fields:
        if combo is None or not combo.isEnabled() or combo.currentData() is not None:
            continue
        text = combo.currentText().strip()
        if not text:
            continue
        idx = combo.findText(text, Qt.MatchExactly)
        if idx >= 0 and combo.itemData(idx) is not None:
            combo.setCurrentIndex(idx)
        else:
            bad.append(label)
    return bad


def validateFilterCombos(fields):
    """checkFilterCombos＋警告框；全部通過回 True。"""
    bad = checkFilterCombos(fields)
    if bad:
        from .ui_common import msgWarning
        msgWarning("欄位內容不在清單",
                   "以下欄位輸入的內容不在清單中，請從下拉清單選取：\n"
                   + "、".join(bad))
    return not bad


def attachComboHint(combo, hint):
    """可打字 combo 的「提示文字」行為：
    - 第 0 項（空白哨兵）以 hint 文字呈現，灰字／黑字由本函式統一負責
      （不再交給呼叫端 stylesheet；`lib.theme.HINT_COLOR`／`TEXT_COLOR`）
    - 點入（focus-in）時若仍是提示文字 → 自動清空，直接可打字
    - 離開（focus-out）時若沒選任何項目且沒打字 → 還原提示文字
    對 setItemText(0, hint) 的既有慣例做補強；重複呼叫安全（filter 只裝一次，
    顏色相關 signal 連線也不會重複疊加）。

    ⚠️ 顏色判斷不可用 `currentIndexChanged` + `idx == 0`（舊寫法，
    `tabs/tab_report.py` 曾這樣手刻過）：`setupFilterCombo` 裝的
    `_onTextChanged` 在使用者打字時會 `combo.blockSignals(True)` 重建清單，
    重建後 index 恆為 0，`currentIndexChanged` 結構上不會在打字期間觸發，
    導致自訂輸入的文字永遠顯示成灰色（回歸過兩三次）。改為直接檢查「目前
    是否正在顯示提示文字」（`currentData() is None` 且 `currentText() == hint`），
    不依賴 index／signal 種類。
    """
    combo.setItemText(0, hint)

    def _repaint():
        showing_hint = (combo.currentData() is None
                        and combo.currentText() == hint)
        # ⚠️ 必須連 `:disabled` 一起寫。這份樣式設在 combo 元件本身，優先度高於
        # app 層公版，只寫基底的話會把公版的 `QComboBox:disabled { color:#aeaeb2 }`
        # 蓋掉——唯讀模式下陳報頁的案類欄文字就不會變灰，畫面變成「輸入框灰了、
        # 按鈕灰了，案類的字還是黑的」（2026-08-07 實測確認，見 PITFALLS QSS-8）。
        combo.setStyleSheet(
            "QComboBox { color: %s; }"
            "QComboBox:disabled { color: %s; }"
            % (HINT_COLOR if showing_hint else TEXT_COLOR, HINT_COLOR)
        )

    if getattr(combo, "_hint_filter", None) is not None:
        combo._hint_filter._hint = hint
        _repaint()
        return

    class _HintFilter(QObject):
        def __init__(self, parent):
            super().__init__(parent)
            self._hint = hint

        def _clearIfHint(self):
            if combo.currentData() is None and \
               combo.currentText() == self._hint:
                combo.clearEditText()

        def eventFilter(self, obj, event):
            if event.type() == QEvent.FocusIn:
                if combo.currentData() is None and \
                   combo.currentText() == self._hint:
                    # singleShot：等 Qt 完成 focus 的預設處理（游標定位）後再清
                    # ⚠️ 延後執行時要「再確認一次仍在顯示提示文字」才清：點下拉鈕
                    # 是同一下取得焦點＋展開清單，使用者在本次延後動作跑到之前就
                    # 選好人名時，無條件 clearEditText 會把剛帶入的姓名清成空白，
                    # 症狀＝空白欄第一次下拉選了沒反應、要再拉一次（實測踩過）。
                    QTimer.singleShot(0, self._clearIfHint)
                    QTimer.singleShot(0, _repaint)
            elif event.type() == QEvent.FocusOut:
                if combo.currentData() is None and \
                   not combo.currentText().strip():
                    combo.setEditText(self._hint)
                    QTimer.singleShot(0, _repaint)
            return False

    f = _HintFilter(combo)
    # FocusIn 依平台/焦點路徑可能送 combo 本體或 lineEdit，兩邊都裝才不漏接
    combo.installEventFilter(f)
    combo.lineEdit().installEventFilter(f)
    combo._hint_filter = f   # 防 GC
    combo.lineEdit().textEdited.connect(lambda _text: _repaint())
    combo.currentIndexChanged.connect(lambda _idx: _repaint())
    _repaint()


def refreshFilterCombo(combo, data_list, alias_map=None):
    """
    重新載入 combo 的選項，保留目前選取。
    若原選取項目已不在新列表中（例如離職），自動回到空白。
    alias_map 同 setupFilterCombo，有別名需求時傳入。
    """
    current_data = combo.currentData()
    setupFilterCombo(combo, data_list, alias_map=alias_map)
    if current_data is not None:
        for i in range(combo.count()):
            if combo.itemData(i) == current_data:
                combo.setCurrentIndex(i)
                return
    # 找不到 → 保持空白（index 0）
    combo.setCurrentIndex(0)


# ── 表格整排 hover（自 tab_archive 抽出，通用） ───────────────
class RowHoverFilter(QObject):
    """追蹤滑鼠在 viewport 上的列號，供 RowHoverDelegate 使用。
    需存成屬性防 GC；在 table.viewport() 上 installEventFilter。"""
    def __init__(self, table):
        super().__init__(table)
        self._table = table
        table.destroyed.connect(self._clearTable)
        self.row = -1

    def _clearTable(self, _destroyed=None):
        self._table = None

    def eventFilter(self, obj, event):
        t = self._table
        if t is None:
            return False
        if obj is t.viewport():
            if event.type() == QEvent.MouseMove:
                idx = t.indexAt(event.pos())
                new = idx.row() if idx.isValid() else -1
                if new != self.row:
                    self.row = new
                    t.viewport().update()
            elif event.type() == QEvent.Leave:
                if self.row != -1:
                    self.row = -1
                    t.viewport().update()
        return False


class RowHoverDelegate(QStyledItemDelegate):
    """非選中列：整排 hover 時填 #eaf1f8。"""
    _HOVER_COLOR = QColor("#eaf1f8")

    def __init__(self, hover_filter, parent=None):
        super().__init__(parent)
        self._hf = hover_filter

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        is_selected = bool(opt.state & QStyle.State_Selected)
        if not is_selected and index.row() == self._hf.row:
            painter.fillRect(opt.rect, self._HOVER_COLOR)
            opt.state &= ~QStyle.State_MouseOver
        # 移除目前格焦點虛框（黑框/藍線），只保留選取底色
        opt.state &= ~QStyle.State_HasFocus
        super().paint(painter, opt, index)


class LinkCursorFilter(QObject):
    """純 item 連結欄（資料庫瀏覽／歸檔的編號欄）的滑鼠游標處理：
    滑到「可點擊的編號格」顯示手指游標，離開還原箭頭。
    可否點擊以該格字型是否帶底線判定（與 applyLinkStyle 同一來源），
    故權限切換 clickable 後游標自動跟著對，不需另外同步狀態。
    需存成屬性防 GC；在 table.viewport() 上 installEventFilter。"""
    def __init__(self, table, link_col):
        super().__init__(table)
        self._table = table
        table.destroyed.connect(self._clearTable)
        self._col = link_col

    def _clearTable(self, _destroyed=None):
        self._table = None

    def eventFilter(self, obj, event):
        t = self._table
        if t is None:
            return False
        if obj is t.viewport():
            if event.type() == QEvent.MouseMove:
                idx = t.indexAt(event.pos())
                hand = False
                if idx.isValid() and idx.column() == self._col:
                    it = t.item(idx.row(), self._col)
                    if it is not None and it.text() and it.font().underline():
                        hand = True
                t.viewport().setCursor(
                    Qt.PointingHandCursor if hand else Qt.ArrowCursor)
            elif event.type() == QEvent.Leave:
                t.viewport().setCursor(Qt.ArrowCursor)
        return False


class TwoLineElideLabel(QLabel):
    """固定 2 行高度的標籤：
    - 一般文字 1～2 行正常顯示（中文逐字、長英數任意位置皆可斷行）
    - 超過 2 行時，第 2 行尾以 '…' 省略，完整內容放 tooltip
    - 高度固定為 2 行，永不往下長高、不橫向撐寬版面
    """
    MAX_LINES = 2

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._full = text or ""
        fm = self.fontMetrics()
        self.setFixedHeight(fm.lineSpacing() * self.MAX_LINES + 4)
        self.setToolTip(self._full)

    def setText(self, text):
        self._full = text or ""
        self.setToolTip(self._full)
        self.update()

    def text(self):
        return self._full

    def paintEvent(self, ev):
        p = fm = None
        try:
            p = QPainter(self)
            fm = self.fontMetrics()
            w = max(1, self.width())
            full = self._full
            if not full:
                return

            # 用 QTextLayout 找第 1 行斷點（允許任意位置斷行，長英數串才會斷）
            opt = QTextOption()
            opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
            tl = QTextLayout(full, self.font())
            tl.setTextOption(opt)
            tl.beginLayout()
            line0 = tl.createLine()
            line0.setLineWidth(w)
            n0 = line0.textLength()
            tl.endLayout()

            ascent = fm.ascent()
            ls = fm.lineSpacing()

            text0 = full[:n0]
            p.drawText(0, ascent, text0)

            rest = full[n0:]
            if rest:
                if fm.horizontalAdvance(rest) > w:
                    rest = fm.elidedText(rest, Qt.TextElideMode.ElideRight, w)
                p.drawText(0, ls + ascent, rest)
        finally:
            if p is not None:
                p.end()
