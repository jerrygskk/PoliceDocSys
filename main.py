import sys
import os
import importlib
import traceback
import logging

# 必須在下方 import 期間的 _setup_error_handler() 之前：error.log 跟著資料庫走。
from lib.db_utils import resolveDbDir

# 壓掉 Qt DirectWrite 字型警告（MS Sans Serif 找不到屬正常現象，不影響功能）
os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.fonts.warning=false")

# ──────────────────────────────────────────────
# 全域錯誤處理：寫入 error.log + Windows 事件檢視器
# ──────────────────────────────────────────────
_LOG_MAX_BYTES = 1 * 1024 * 1024   # error.log 超過 1MB 即輪替（保留一份 .old）

def _setup_error_handler(product_name=None):
    if product_name is None:
        product_name = os.environ.get(
            "POLICE_DOCSYS_PRODUCT_NAME", "公文收發管理系統")
    # 放資料庫旁：從捷徑啟動時 exe 在本機、資料庫在網路上，log 要讓維護人員在網路上拿得到。
    log_path = os.path.join(resolveDbDir(), 'error.log')
    # 單檔輪替：超過上限就把現檔改名 .old（只留一份），避免長期現場無限增長。
    # 全程靜默——輪替失敗絕不能擋住錯誤記錄本身。
    try:
        if os.path.getsize(log_path) > _LOG_MAX_BYTES:
            old = log_path + '.old'
            if os.path.exists(old):
                os.remove(old)
            os.replace(log_path, old)
    except OSError:
        pass
    # 開檔失敗（網路斷、沒有寫入權限）就不掛檔案紀錄：這裡在 import 期間執行，
    # 拋錯會讓程式無聲消失，走不到 runApplication 的「找不到資料庫」提示。
    try:
        logging.basicConfig(
            filename=log_path,
            level=logging.ERROR,
            format='%(asctime)s %(levelname)s\n%(message)s\n' + '-'*60,
            encoding='utf-8',
        )
    except OSError:
        pass

    def _handle_exception(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        msg = ''.join(traceback.format_exception(exc_type, exc_value, exc_tb))

        # 1. 寫入 error.log
        logging.error(msg)

        # 2. 寫入 Windows 事件檢視器（僅 Windows 且有 pywin32）
        try:
            import win32evtlog
            import win32evtlogutil
            win32evtlogutil.ReportEvent(
                product_name,
                1,
                eventType=win32evtlog.EVENTLOG_ERROR_TYPE,
                strings=[msg],
            )
        except Exception:
            pass  # 沒有 pywin32 或非 Windows 時靜默跳過

        # 3. 彈出錯誤視窗（QApplication 存在時）
        try:
            from PySide6.QtWidgets import QApplication
            from ui_utils import msgCritical as _msgCritical
            from lib.db_utils import friendlyErrorMessage as _friendly
            if QApplication.instance():
                _msgCritical("系統錯誤", _friendly(exc_type, exc_value))
        except Exception:
            pass

    sys.excepthook = _handle_exception

_setup_error_handler()

from PySide6.QtWidgets import QApplication, QDialog
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QFont

from lib.theme import APPLE_STYLE, apply_light_palette
from lib.version import __version__
from lib.db_utils import getResourcePath
from ui_utils import loadUi, msgInfo, installDateEditInputGuard
from lib.auth_manager import AuthManager
from lib.app_profile import AppProfile, FULL_PROFILE, visibleTabKeys
from res import resources_rc  # 註冊 Qt resource（arrow.svg）


# ──────────────────────────────────────────────
# Tab 建立：集中式 key → (模組路徑, 類別名) 對照，供 DocumentManager 依
# profile.tab_keys 組裝。刻意不在檔頭 import 各分頁類別，維持逐頁隔離：
# 獨立版（ENTRY_PROFILE）不含列印頁，不應為了 import 用不到的分頁而連帶
# 付出成本。⚠️ 階段 3 起 tabs/tab_print.py 已不再於模組層引入 matplotlib
# （產品路徑一律走 Qt 繪圖，見 lib/print_canvas.py／
# tools/check_no_matplotlib.py），本段延遲載入與 matplotlib 無關。
# 實際類別在 create_tab() 建立當下才用 importlib 解析並快取。
# ──────────────────────────────────────────────
TAB_CLASSES = {
    "assignment_issue":  ("tabs.tab_dispatch", "TabDispatch"),
    "assignment_receive": ("tabs.tab_receive", "TabReceive"),
    "report":            ("tabs.tab_report", "TabReport"),
    "reward":            ("tabs.tab_reward", "TabReward"),
    "ticket":            ("tabs.tab_ticket", "TabTicket"),
    "print":             ("tabs.tab_print", "TabPrint"),
    "browse":            ("tabs.tab_dbbrowse", "TabDBBrowse"),
    "archive":           ("tabs.tab_archive", "TabArchive"),
    "settings":          ("tabs.tab_settings", "TabSettings"),
    "audit":             ("tabs.tab_audit", "TabAudit"),
}


def _resolve_tab_class(key):
    module_path, class_name = TAB_CLASSES[key]
    module = importlib.import_module(module_path)
    return getattr(module, class_name)


# key → factory(tab_widget, db_path, profile)：只有需要額外接收 profile 能力設定
# （瀏覽白名單／設定模組）的 Tab 才登記於此；其餘 Tab 一律走
# _resolve_tab_class(key)(tabs, db_path)，不在建立迴圈散落 if 判斷。
TAB_FACTORIES = {
    "browse": lambda tabs, db_path, profile: _resolve_tab_class("browse")(
        tabs, db_path, allowed_keys=profile.browse_keys),
    "settings": lambda tabs, db_path, profile: _resolve_tab_class("settings")(
        tabs, db_path, profile=profile),
}


def create_tab(key, tab_widget, db_path, profile):
    factory = TAB_FACTORIES.get(key)
    if factory is not None:
        return factory(tab_widget, db_path, profile)
    return _resolve_tab_class(key)(tab_widget, db_path)


# ──────────────────────────────────────────────
# DocumentManager：視窗容器，管理所有 Tab
# ──────────────────────────────────────────────
class DocumentManager:
    """
    新增 Tab 只需：
      1. 在 tabs/ 新增 tab_xxx.py 並實作 BaseTab
      2. 在 tabs/__init__.py 的 _TAB_MODULES 登記 {類別名: 子模組名}（延遲載入用）
      3. 在 TAB_CLASSES 登記 {key: (模組路徑, 類別名)}，並於各 AppProfile.tab_keys 排入該 key
    """
    TAB_CLASSES = TAB_CLASSES

    def __init__(self, tab_index=0, prefetch=None, progress=None, profile: AppProfile = FULL_PROFILE):
        self.profile = profile
        self.db_path   = getResourcePath("dbfile.db")
        self.window    = loadUi(getResourcePath("layouts/Layout1.ui"))
        if not self.window:
            return

        self.tab_widget = getattr(self.window, 'tabWidget', None)

        # Layout1.ui 固定收錄完整版 11 頁（依 FULL_PROFILE.tab_keys 原始順序）；
        # 非完整版 profile 移除未允許的頁籤，剩餘頁籤即依原相對順序重新編號，
        # 恰好對應 profile.tab_keys 的新 index（由高到低移除，避免移除時索引位移）。
        if self.tab_widget:
            keep = set(self.profile.tab_keys)
            for i in range(len(FULL_PROFILE.tab_keys) - 1, -1, -1):
                if FULL_PROFILE.tab_keys[i] not in keep:
                    self.tab_widget.removeTab(i)

        self.tab_index_by_key = {
            key: idx for idx, key in enumerate(self.profile.tab_keys)
        }

        # 頁籤文字與主選單同一來源（menu_labels），避免出現「主選單寫系統設定、
        # 進去卻叫資料庫設定」的不一致；完整版 labels 與 .ui 逐字相同＝無變化。
        if self.tab_widget:
            for key, idx in self.tab_index_by_key.items():
                label = self.profile.menu_labels.get(key)
                if label:
                    self.tab_widget.setTabText(idx, label)

        self.tabs = {}
        for key, idx in self.tab_index_by_key.items():
            tab = create_tab(key, self.tab_widget, self.db_path, self.profile)
            tab._manager = self          # 供 Tab 取得其他 Tab（如還原後清快取）
            tab.setup(idx)
            self.tabs[idx] = tab

        self._IDX_SETTINGS = self.tab_index_by_key.get("settings")
        self._IDX_DBBROWSE = self.tab_index_by_key.get("browse")
        self._IDX_AUDIT    = self.tab_index_by_key.get("audit")
        self._pending_tab_key = None
        # 降權判定用：記住上一次已知身分，role_changed 只帶新身分、帶不出舊的
        self._last_known_role = AuthManager.instance().current_role

        # 瀏覽頁三表：用啟動預查資料分段建表，逐表更新載入進度條（65~100%）。
        # 建表必須在主執行緒，故放在此處（非背景 worker）；processEvents 讓進度條即時重繪。
        from PySide6.QtWidgets import QApplication
        from lib.loading_screen import BUILD_STEPS
        browse = self.tabs.get(self._IDX_DBBROWSE)
        if browse and hasattr(browse, 'buildInitial'):
            bdata = (prefetch or {}).get('browse', {})
            # 瀏覽白名單與預載範圍各自獨立：只跑 profile.preload_keys 允許的 key，
            # 其餘（如獨立版空 tuple）略過，不建對應子頁的表。
            for key, label, pct in BUILD_STEPS:
                if key not in self.profile.preload_keys:
                    continue
                if progress:
                    progress(label, pct)
                    QApplication.processEvents()
                browse.buildInitial(key, rows=bdata.get(key))
            browse.markLoaded()
            if progress:
                progress("完成", 100)
                QApplication.processEvents()

        if self.tab_widget:
            self.tab_widget.setCurrentIndex(tab_index)
            self.tab_widget.currentChanged.connect(self._onTabChanged)
            self._prev_tab_index = tab_index
            # 分頁列右上角 ? 鈕（依當前頁開說明）＋ 各欄位 tooltip
            from ui_utils import attachHelpButton
            attachHelpButton(self.tab_widget, self.window,
                             tab_keys=self.profile.tab_keys)
            self._applyTabVisibility(AuthManager.instance().current_role)

        # 標題隨身份切換
        self._base_title = self.profile.product_name
        self._updateTitle(AuthManager.instance().current_role)
        AuthManager.instance().role_changed.connect(self._updateTitle)
        AuthManager.instance().role_changed.connect(self._onRoleChanged)

        # 閒置逾時（分）可於設定頁「系統設定」調整，存 App_Settings；
        # 啟動時讀一次，之後由設定頁存檔透過 applyIdleTimeouts() 即時更新；
        # 讀不到／不合法走預設（登出 10、關閉 14.5），
        # 0＝停用該機制（不啟動計時器）。自動登出：僅管理者／歸檔管理計時。
        from lib.db_utils import getIdleTimeoutsMs
        logout_ms, close_ms = getIdleTimeoutsMs(self.db_path)
        self._IDLE_TIMEOUT_MS = logout_ms
        self._idle_timer = QTimer(self.window)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(self._onIdleTimeout)
        # 閒置自動關閉整支程式（不分身分，一律計時）。
        # ⚠️ 預設 14.5 分刻意設在 Windows（AD 部署）15 分鐘鎖螢幕之前：DB／鎖檔在
        # SMB 網路碟，本程式須趕在系統把畫面切回登入前先關閉、清掉 dbfile.lock，
        # 否則 A 的程式在鎖螢幕後仍於背景續跑並更新心跳，會一直卡住別台電腦的 B 登入。
        # 現場調整此值時務必維持「低於該單位鎖螢幕時間」（此約束不放 UI，維護者默契）；
        # 設 0 停用時同樣要自行承擔上述 SMB 鎖檔風險。
        self._CLOSE_TIMEOUT_MS = close_ms
        # 閒置關閉分兩段：關閉前 _CLOSE_WARN_MS 先亮紅色橫幅並每秒倒數，歸零才真正
        # 關閉，給使用者搶救未送出輸入的機會（任何操作即取消）。關閉「總時限」不變，
        # 故不影響搶在鎖螢幕前關閉的鐵則（見 _onIdleClose 註解）。
        self._close_timer = QTimer(self.window)      # 前段：計到「開始警示」
        self._close_timer.setSingleShot(True)
        self._close_timer.timeout.connect(self._onIdleWarn)
        self._countdown_timer = QTimer(self.window)  # 後段：每秒倒數
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._onCountdownTick)
        self._buildIdleBanner()
        if self._CLOSE_TIMEOUT_MS > 0:
            self._resetCloseTimer()
        self._installIdleFilter()

    _CLOSE_WARN_MS = 90 * 1000   # 關閉前多久開始倒數警示（技術參數，不放 UI）

    def applyIdleTimeouts(self):
        """重讀閒置逾時並即時套用（設定頁存檔後由 TabSettings 呼叫）。

        踩過：分鐘數只在開機時讀一次，現場把自動登出 1 分改成 10 分並存檔後，
        正在跑的那支仍拿著舊的 1 分照樣把人踢出去，看起來像存檔沒生效。

        兩個計時器一律「重新起算」而非換算剩餘：新值較短時不會沿用舊的長倒數，
        新值較長時也不會留著舊的短倒數。自動關閉重新起算只會比原本早關或等長，
        不牴觸「趕在單位鎖螢幕前關掉、清乾淨 dbfile.lock」那條鐵則。
        """
        from lib.db_utils import getIdleTimeoutsMs
        logout_ms, close_ms = getIdleTimeoutsMs(self.db_path)
        self._IDLE_TIMEOUT_MS = logout_ms
        self._CLOSE_TIMEOUT_MS = close_ms
        # 自動登出僅管理者／歸檔管理計時（與事件過濾器同一條件）
        if logout_ms > 0 and AuthManager.instance().is_manager():
            self._idle_timer.start(logout_ms)
        else:
            self._idle_timer.stop()
        if close_ms > 0:
            self._resetCloseTimer()     # 內含停倒數、藏橫幅
        else:
            self._close_timer.stop()
            self._countdown_timer.stop()
            if getattr(self, "_idle_banner", None):
                self._idle_banner.setVisible(False)

    def _buildIdleBanner(self):
        """在主視窗中央 layout 頂端（QTabWidget 之上）插一條隱藏紅色橫幅。
        置於分頁之外＝應用程式層級，不論停在哪個 Tab 都看得見。"""
        from PySide6.QtWidgets import QLabel
        self._idle_banner = QLabel("")
        self._idle_banner.setStyleSheet(
            "QLabel { background-color: #fdecea; color: #c0392b; "
            "border: 1px solid #e74c3c; border-radius: 6px; "
            "padding: 8px 12px; font-weight: 600; }")
        self._idle_banner.setAlignment(Qt.AlignCenter)
        self._idle_banner.setVisible(False)
        central = self.window.centralWidget()
        lay = central.layout() if central else None
        if lay:
            lay.insertWidget(0, self._idle_banner)

    def _resetCloseTimer(self):
        """使用者有操作時重設閒置關閉：停倒數、藏橫幅、重新計到警示點。0＝停用。"""
        self._countdown_timer.stop()
        if getattr(self, "_idle_banner", None):
            self._idle_banner.setVisible(False)
        if self._CLOSE_TIMEOUT_MS > 0:
            pre = max(0, self._CLOSE_TIMEOUT_MS - self._CLOSE_WARN_MS)
            self._close_timer.start(pre)

    def _onIdleWarn(self):
        """前段到點：亮橫幅並啟動每秒倒數。倒數秒數＝警示視窗長度
        （關閉總時限＝前段＋警示段，維持不變）。"""
        warn_portion = min(self._CLOSE_WARN_MS, self._CLOSE_TIMEOUT_MS)
        self._countdown_remaining = max(1, round(warn_portion / 1000))
        self._updateIdleBanner()
        if getattr(self, "_idle_banner", None):
            self._idle_banner.setVisible(True)
        self._countdown_timer.start()

    def _onCountdownTick(self):
        self._countdown_remaining -= 1
        if self._countdown_remaining <= 0:
            self._countdown_timer.stop()
            self._onIdleClose()
            return
        self._updateIdleBanner()

    def _updateIdleBanner(self):
        if getattr(self, "_idle_banner", None):
            self._idle_banner.setText(
                f"閒置過久，系統將於 {self._countdown_remaining} 秒後自動關閉，"
                "移動滑鼠或按任意鍵即可繼續使用。")

    def _updateTitle(self, role):
        suffix = {'admin': '管理者模式', 'archive': '歸檔管理'}.get(role, '一般使用者')
        self.window.setWindowTitle(f"{self._base_title}  [{suffix}]  - v{__version__}")
        # 登入時啟動計時，登出時停掉（管理者與歸檔管理皆計時）；0＝停用
        if hasattr(self, '_idle_timer'):
            if role in ('admin', 'archive') and self._IDLE_TIMEOUT_MS > 0:
                self._idle_timer.start(self._IDLE_TIMEOUT_MS)
            else:
                self._idle_timer.stop()

    def _installIdleFilter(self):
        """安裝全域事件過濾器，監聽使用者操作以重設閒置計時。"""
        from PySide6.QtCore import QObject, QEvent

        mgr = self
        class _IdleFilter(QObject):
            def eventFilter(self, obj, ev):
                t = ev.type()
                if t in (QEvent.MouseButtonPress, QEvent.MouseMove,
                         QEvent.KeyPress, QEvent.Wheel):
                    # 任何操作都重設「自動關閉」計時（含停倒數／藏橫幅；0＝停用不計時）
                    if mgr._CLOSE_TIMEOUT_MS > 0:
                        mgr._resetCloseTimer()
                    # 「自動登出」計時僅管理者／歸檔管理
                    if AuthManager.instance().is_manager() and mgr._IDLE_TIMEOUT_MS > 0:
                        mgr._idle_timer.start(mgr._IDLE_TIMEOUT_MS)
                return False

        self._idle_filter = _IdleFilter()
        from PySide6.QtWidgets import QApplication
        QApplication.instance().installEventFilter(self._idle_filter)

    def _onIdleTimeout(self):
        if AuthManager.instance().is_manager():
            AuthManager.instance().logout()
            mins = self._IDLE_TIMEOUT_MS / 60000  # 分鐘數可設定，訊息須帶實際值（勿寫死）
            msgInfo("自動登出",
                    f"閒置已超過 {mins:g} 分鐘，已自動登出，請重新登入。", self.window)

    def _onIdleClose(self):
        # 閒置 14 分半自動關閉整支程式（靜默，僅 error.log 留痕）。
        # 用 os._exit 硬關，不走 app.quit()：若此刻有 modal exec()（HELP／確認框／
        # 編輯彈窗／原生檔案對話框）開著，quit() 只會退掉最內層那個迴圈、關不掉主程式
        # （且 _close_timer 為 single-shot、已觸發過不再重啟＝自動關閉就此失效）。
        # os._exit 不受巢狀事件迴圈影響，一定結束；但 aboutToQuit／atexit 不會跑到，
        # 故結束前先手動清掉自己的鎖檔。
        import os
        _mins = self._CLOSE_TIMEOUT_MS / 60000  # 分鐘數可設定，log 帶實際值（勿寫死）
        logging.error(f"閒置已超過 {_mins:g} 分鐘，自動關閉程式。")
        cb = getattr(self, "_cleanup_lock_cb", None)
        if cb:
            try:
                cb()
            except Exception:
                pass
        logging.shutdown()
        os._exit(0)

    def tab_index(self, key):
        """profile 允許的 Tab key → 實際 tabWidget index；不存在回傳 None。"""
        return self.tab_index_by_key.get(key)

    def _visibleTabKeys(self, role=None):
        role = role or AuthManager.instance().current_role
        return visibleTabKeys(role, self.profile)

    def _isTabVisible(self, key, role=None):
        return key in self._visibleTabKeys(role)

    def _applyTabVisibility(self, role, prompt_login=False):
        """依身分顯隱分頁；當前頁已不可見時退回設定頁。

        `prompt_login=True`（降權路徑專用）會另外記住原本那一頁並在設定頁亮出
        登入畫面，密碼輸入正確後自動切回去——與從主選單點到受限功能時同一套
        機制（`requestTab`）。啟動時的第一次套用不帶此旗標：那時使用者還沒
        待在任何一頁上，不該跳登入提示。"""
        visible = set(self._visibleTabKeys(role))
        current = self.tab_widget.currentIndex()
        current_key = next(
            (key for key, index in self.tab_index_by_key.items()
             if index == current),
            None,
        )

        if current_key not in visible and self._IDX_SETTINGS is not None:
            if prompt_login and current_key is not None:
                self._routeToLogin(current_key)
            else:
                self.tab_widget.setCurrentIndex(self._IDX_SETTINGS)
                self._prev_tab_index = self._IDX_SETTINGS

        for key, index in self.tab_index_by_key.items():
            self.tab_widget.setTabVisible(index, key in visible)

    def _routeToLogin(self, key):
        """切到設定頁的登入畫面，並記住原本那一頁（登入成功後自動回去）。"""
        self._pending_tab_key = key
        settings = self.tabs.get(self._IDX_SETTINGS)
        label = self.profile.menu_labels.get(key, key)
        if settings and hasattr(settings, "showLoginPrompt"):
            settings.showLoginPrompt(label)
        self.tab_widget.setCurrentIndex(self._IDX_SETTINGS)
        self._prev_tab_index = self._IDX_SETTINGS

    def _closeOpenDialogs(self):
        """降權當下關閉所有開啟中的對話框，未完成的輸入一律不保留。

        ⚠️ 這是「權限在 modal 開啟期間掉下來」的正解：Qt modal 有自己的巢狀
        事件迴圈，按鈕反灰、頁籤隱藏、stack 遮罩都攔不住已經開啟的視窗，
        回到 handler 後仍會用舊權限往下做。與其在每條流程各補一道「確認後
        再檢查一次」，不如讓確認鈕根本按不到——使用者按不下去，就不會有
        「按了才發現沒權限」的情形，日後新增的視窗也自動涵蓋。
        維護者裁示：確認鍵按下前一律視同未改變，故未完成的輸入直接丟棄、
        不保留、不寫任何中繼紀錄。

        ⚠️ **關不掉原生檔案對話框**（`QFileDialog` 走系統視窗時，如歸檔選檔、
        備份選檔）：那不是本程式的 QDialog，沒有控制權。該類流程仍倚賴既有的
        「確認後再複核身分」（見 DEVELOPER §10「執行時權限複核」）。"""
        from PySide6.QtWidgets import QApplication, QDialog
        for widget in QApplication.topLevelWidgets():
            if not isinstance(widget, QDialog):
                continue
            try:
                if widget.isVisible():
                    widget.reject()
            except RuntimeError:
                continue    # 已被回收的 C++ 物件（同批關閉時可能連帶消失）

    def requestTab(self, key):
        index = self.tab_index(key)
        if index is None:
            self._pending_tab_key = None
            return False

        if self._isTabVisible(key):
            self._pending_tab_key = None
            self.tab_widget.setCurrentIndex(index)
            self._prev_tab_index = index
            return True

        self._pending_tab_key = key
        settings = self.tabs.get(self._IDX_SETTINGS)
        label = self.profile.menu_labels.get(key, key)
        if settings and hasattr(settings, "showLoginPrompt"):
            settings.showLoginPrompt(label)
        self.tab_widget.setCurrentIndex(self._IDX_SETTINGS)
        self._prev_tab_index = self._IDX_SETTINGS
        return False

    def _onRoleChanged(self, role):
        # 降權（手動登出／閒置自動登出／變更密碼後自動登出，三者共用本訊號）：
        # 先關掉所有開啟中的對話框，再處理分頁顯隱。順序不可對調——先關窗才能
        # 確保沒有任何 modal 還停在舊權限的巢狀事件迴圈裡。
        lost = set(self._visibleTabKeys(self._last_known_role)) - set(
            self._visibleTabKeys(role))
        self._last_known_role = role
        if lost:
            self._closeOpenDialogs()

        # 先取走「登入前記下的待前往目標」再套顯隱：降權時 `_applyTabVisibility`
        # 會把當前頁記成新的待前往目標，若順序對調會被這裡當成舊值清掉。
        pending = self._pending_tab_key
        self._pending_tab_key = None
        self._applyTabVisibility(role, prompt_login=bool(lost))
        if pending and self._isTabVisible(pending):
            self.requestTab(pending)

    def _onTabChanged(self, index):
        from ui_utils import autoResizeTable
        tab_obj = self.tabs.get(index)
        if not tab_obj:
            self._prev_tab_index = index
            return

        # 從設定 Tab 切出來：先處理未儲存的排序變更（D3c）
        settings_tab = self.tabs.get(self._IDX_SETTINGS)
        if (self._pending_tab_key
                and self._prev_tab_index == self._IDX_SETTINGS
                and index != self._IDX_SETTINGS):
            self._pending_tab_key = None
        if (self._prev_tab_index == self._IDX_SETTINGS
                and settings_tab
                and hasattr(settings_tab, '_promptUnsaved')):
            settings_tab._promptUnsaved(context="leave")

        # 只有「從設定 Tab 切出來 且 有實際改過資料」才刷新參照表
        # 一次刷新所有 Tab，避免之後切其他 Tab 時 dirty 已被清掉
        if (self._prev_tab_index == self._IDX_SETTINGS
                and settings_tab
                and getattr(settings_tab, '_ref_dirty', False)):
            for idx, t in self.tabs.items():
                if idx != self._IDX_SETTINGS:
                    # 通知瀏覽/歸檔頁：參照表改過 → on_activated 內就地輕量刷 ref 欄
                    setattr(t, "_ref_changed", True)
                    t.on_activated()
            settings_tab._ref_dirty = False

        # 切「到」設定 Tab：重載當前子頁（放棄未存排序、與 DB 同步）
        if (index == self._IDX_SETTINGS
                and settings_tab
                and hasattr(settings_tab, 'on_activated')):
            settings_tab.on_activated()

        # 切到資料庫瀏覽／操作紀錄：前者比對各表資料指紋，後者重載稽核紀錄，
        # 讓其他頁的新增、修改、刪除在切頁後立即反映。
        if (index in (self._IDX_DBBROWSE, self._IDX_AUDIT)
                and tab_obj
                and hasattr(tab_obj, 'on_activated')):
            tab_obj.on_activated()

        self._prev_tab_index = index

        def _resize():
            # 150ms 內若已切到別的 Tab，放棄（避免 resize 到舊 Tab）
            if self.tab_widget.currentIndex() != index:
                return
            for t in tab_obj.get_tables():
                if t and t.columnCount() > 0:
                    autoResizeTable(t)

        def _setFocus():
            # 同上守門：延遲期間切走則不搶焦點
            if self.tab_widget.currentIndex() != index:
                return
            w = tab_obj.get_focus_widget()
            if w:
                w.setFocus()

        QTimer.singleShot(150, _resize)
        QTimer.singleShot(50, _setFocus)


# ──────────────────────────────────────────────
# MainMenu：主選單
# ──────────────────────────────────────────────
class MainMenu:
    # key → 共用 main_menu.ui 內既有按鈕物件名；同一份 .ui 給完整版與獨立版共用，
    # 差異只在「哪些 key 出現在 profile.menu_keys」，不是另建 .ui。
    MENU_BUTTONS = {
        'assignment_issue':  'btn_report_assignment',
        'assignment_receive': 'btn_receive_assignment',
        'report':            'btn_report_case',
        'reward':             'btn_reward',
        'ticket':             'btn_ticket',
        'print':              'btn_generate_receipt',
        'browse':             'btn_dbbrowse',
        'archive':            'btn_archive',
        'settings':           'btn_settings',
        'audit':              'btn_audit',
    }

    # 各功能磚格圖示（qrc 別名 :/menu/，於程式內套用以免 QUiLoader 解析 resource 問題）
    ICON_MAP = {
        'assignment_issue':  ':/menu/dispatch.svg',
        'assignment_receive': ':/menu/receive.svg',
        'report':             ':/menu/report.svg',
        'reward':             ':/menu/reward.svg',
        'ticket':             ':/menu/ticket.svg',
        'print':              ':/menu/print.svg',
        'browse':             ':/menu/browse.svg',
        'archive':            ':/menu/archive.svg',
        'settings':           ':/menu/settings.svg',
        'audit':              ':/menu/audit.svg',
    }

    def __init__(self, profile: AppProfile, tab_index_by_key):
        from PySide6.QtGui import QIcon
        from PySide6.QtCore import QSize
        import math

        self.profile = profile
        self.tab_index_by_key = dict(tab_index_by_key)

        self.ui = loadUi(getResourcePath("layouts/main_menu.ui"))
        if not self.ui:
            sys.exit(1)

        self.selected_tab_key = None

        # 版本號顯示（單一來源 lib/version.py）
        version_label = getattr(self.ui, 'versionLabel', None)
        if version_label:
            version_label.setText(f"Ver: {__version__}")

        title_label = getattr(self.ui, 'titleLabel', None)
        if title_label:
            title_label.setText(profile.product_name)

        # 視窗標題列也跟著 profile（.ui 內寫死完整版名稱，獨立版會顯示錯的產品名）
        self.ui.setWindowTitle(f"{profile.product_name} - 主選單")

        # 共用 .ui 上所有候選按鈕（不論本 profile 是否允許）
        all_buttons = {
            key: getattr(self.ui, btn_name, None)
            for key, btn_name in self.MENU_BUTTONS.items()
        }
        all_buttons = {key: btn for key, btn in all_buttons.items() if btn}

        # 只有 profile.menu_keys 內、且該按鈕確實存在於 .ui 的才啟用
        self.buttons_by_key = {}
        for key in profile.menu_keys:
            btn = all_buttons.get(key)
            if not btn:
                continue
            self.buttons_by_key[key] = btn
            icon_path = self.ICON_MAP.get(key)
            if icon_path:
                btn.setIcon(QIcon(icon_path))
                btn.setIconSize(QSize(30, 30))
            label = profile.menu_labels.get(key)
            if label:
                btn.setText(label)
            btn.clicked.connect(lambda checked=False, k=key: self._onSelect(k))

        # 依 profile.menu_keys 順序重排同一個 btnGrid：先清掉全部候選按鈕與舊
        # row/column stretch，再把允許的按鈕依序以 ceil(sqrt(n)) 欄排回（完整版
        # 11 顆＝4 欄、獨立版 4 顆＝2 欄，與現行 11 顆 4 欄版面推導一致，故完整版
        # 排列結果不變）。
        grid = getattr(self.ui, 'btnGrid', None)
        if grid:
            for btn in all_buttons.values():
                grid.removeWidget(btn)
            for row in range(grid.rowCount()):
                grid.setRowStretch(row, 0)
            for col in range(grid.columnCount()):
                grid.setColumnStretch(col, 0)

            ordered = [key for key in profile.menu_keys if key in self.buttons_by_key]
            ncols = max(1, math.ceil(math.sqrt(len(ordered)))) if ordered else 1
            for i, key in enumerate(ordered):
                row, col = divmod(i, ncols)
                grid.addWidget(self.buttons_by_key[key], row, col)

        # 未允許的按鈕一律隱藏；允許的按鈕確保可見
        for key, btn in all_buttons.items():
            btn.setVisible(key in self.buttons_by_key)

        btn_exit = getattr(self.ui, 'btn_exit', None)
        if btn_exit:
            btn_exit.clicked.connect(self.ui.reject)

    def _onSelect(self, key):
        if key not in self.tab_index_by_key:
            msgInfo("提示", "此功能尚未開放，敬請期待")
            return
        self.selected_tab_key = key
        self.ui.accept()


# ──────────────────────────────────────────────
# 進入點
# ──────────────────────────────────────────────
def handleCorruptDb(profile: AppProfile, db_path) -> int:
    """DB 完整性檢查失敗時的處置；回傳 runApplication 要用的 exit code。

    還原＝覆蓋共用 dbfile.db，屬破壞性作業。完整版沿用既有開機救援（「備份還原」
    子頁在程式內，DB 壞到開不了時進不去，故把還原路徑前移到開機期）；獨立版依
    規格完全不提供還原能力（連設定頁的備份還原子頁都不建立），因此這裡也不得
    開救援視窗，只提示改用完整版處理，避免從開機路徑繞過該限制。

    抽成獨立函式是為了讓「哪個 profile 會不會開救援視窗」能被直接測到——
    runApplication 本身跑起來會開視窗、寫鎖檔、動真實 DB，測不得。
    """
    if not profile.allows_db_rescue:
        from ui_utils import msgCritical as _msgCritical
        _msgCritical("資料庫需要修復",
                     "資料庫檔案損毀或無法讀取，本程式不提供還原功能。\n\n"
                     "請改用完整的「公文收發管理系統」進行備份還原。")
        return 1
    from ui_utils.rescue_dialog import runStartupRescue
    runStartupRescue(db_path)   # 內部處理還原＋提示；不論結果都結束程式
    return 0


def _buildDocumentManagerOrExit(loading, results, profile, cleanup_lock):
    """建立主視窗；建構失敗時關閉 loading、回報後以失敗碼結束。"""
    try:
        mgr = DocumentManager(tab_index=0, prefetch=results, progress=loading.setStep,
                              profile=profile)
    except Exception as exc:
        loading.finishAndClose()
        logging.error("".join(traceback.format_exception(
            type(exc), exc, exc.__traceback__)))
        from lib.db_utils import friendlyErrorMessage as _friendly
        from ui_utils import msgCritical as _msgCritical
        _msgCritical("系統錯誤", _friendly(type(exc), exc))
        sys.exit(1)
    mgr._cleanup_lock_cb = cleanup_lock
    return mgr


# 捲軸右鍵選單與「全選」改用 Windows 正式用語（取自 zh-TW user32.dll.mui，
# 2026-10-16 維護者核定整套對齊，與樂透 539 一致）；不分 context，只認原文
WORDING_FIX = {
    "Scroll here": "捲動到這裡",
    "Top": "頂端", "Bottom": "底部",
    "Left edge": "左邊緣", "Right edge": "右邊緣",
    "Page up": "上一頁", "Page down": "下一頁",
    "Page left": "左頁", "Page right": "右頁",
    "Scroll up": "向上捲動", "Scroll down": "向下捲動",
    "Scroll left": "向左捲動", "Scroll right": "向右捲動",
    "Select All": "全選",
}


def _installChineseTranslator(app) -> bool:
    """找到 Qt 官方或打包內的繁中翻譯時安裝；缺檔不影響程式啟動。"""
    from PySide6.QtCore import QLibraryInfo, QTranslator

    class WordingFix(QTranslator):
        def translate(self, context, source, disambiguation=None, n=-1):
            return WORDING_FIX.get(source)  # None＝交給官方翻譯（回空字串會被當成譯文）

        def isEmpty(self):
            return False

    translation_dirs = []
    try:
        qt_dir = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
        if qt_dir:
            translation_dirs.append(qt_dir)
    except Exception:
        pass

    try:
        bundled_dir = getResourcePath("PySide6/translations")
        if bundled_dir and bundled_dir not in translation_dirs:
            translation_dirs.append(bundled_dir)
    except Exception:
        pass

    for directory in translation_dirs:
        qm_path = os.path.join(directory, "qtbase_zh_TW.qm")
        if not os.path.isfile(qm_path):
            continue
        try:
            translator = QTranslator(app)
        except Exception:
            continue
        try:
            loaded = translator.load(qm_path)
        except Exception:
            continue
        if not loaded:
            continue
        try:
            installed = app.installTranslator(translator)
        except Exception:
            continue
        if not installed:
            continue
        app._qtbase_zh_tw_translator = translator
        # 後裝的優先：蓋掉官方詞不達意的幾句
        fix = WordingFix(app)
        app.installTranslator(fix)
        app._wording_fix_translator = fix
        return True
    return False


def _chdirToDbDir():
    """打包版把工作目錄切到資料庫所在資料夾。

    歸檔根目錄、異地備份等設定可以填相對路徑，一直以來都以資料庫所在資料夾為準；
    exe 改從本機執行後若不切換，就會改指到本機。切換失敗略過，交給找不到資料庫的檢查。
    原始碼執行不切換：開發一律從專案根目錄啟動。
    """
    if not getattr(sys, 'frozen', False):
        return
    try:
        os.chdir(resolveDbDir())
    except OSError:
        pass


def _blockIfDbMissing(db_path) -> bool:
    """資料庫檔不存在就提示並回 True（呼叫端結束程式）。

    必須在磁碟空間檢查、鎖檔、備份、建表之前：SQLite 連線遇到不存在的檔案會靜默
    建一份空資料庫，使用者在空庫登錄，資料就分家了（例如直接雙擊本機那支 exe）。
    """
    if os.path.isfile(db_path):
        return False
    from ui_utils import msgCritical as _msgCritical
    _msgCritical("找不到資料庫",
                 f"找不到資料庫檔案：\n{db_path}\n\n"
                 "請從網路上的系統捷徑開啟；若已從捷徑開啟，請確認網路連線正常。")
    return True


def runApplication(profile: AppProfile = FULL_PROFILE) -> int:
    _chdirToDbDir()
    # 共用入口依 profile 重設未捕捉例外來源，避免獨立版記成完整版產品。
    _setup_error_handler(profile.product_name)
    app = QApplication(sys.argv)
    _installChineseTranslator(app)
    installDateEditInputGuard(app)
    app.setFont(QFont("Microsoft JhengHei", 14))
    apply_light_palette(app)  # 不跟 Windows 深色模式走（PITFALLS QSS-9）
    app.setStyleSheet(APPLE_STYLE)

    from PySide6.QtGui import QIcon
    icon_path = getResourcePath("res/buttons/police_badge.svg")
    app.setWindowIcon(QIcon(icon_path))

    db_path = getResourcePath("dbfile.db")
    if _blockIfDbMissing(db_path):
        return 1

    # ── 磁碟空間檢查（純勸導，不擋死）：暫存碟（onefile 解壓）＋ DB 碟（本體與備份）
    #    兩者可能不同顆（DB 常在網路碟），各查各的門檻；訊息帶實際磁碟代號。
    import shutil as _shutil
    from lib.db_utils import diskSpaceChecks as _diskSpaceChecks
    from ui_utils import confirmBox as _confirmBox
    _low_disks = []
    for _root, _need in _diskSpaceChecks(db_path):
        try:
            _free = _shutil.disk_usage(_root).free
        except OSError:
            continue   # 讀不到（如網路碟瞬斷）不勸導，交後續錯誤處理
        if _free < _need:
            _drive = os.path.splitdrive(os.path.abspath(_root))[0] or _root
            _low_disks.append(f"{_drive} 可用空間僅剩 {_free // (1024 * 1024)} MB")
    if _low_disks and not _confirmBox(
            "磁碟空間不足",
            "\n".join(_low_disks),
            confirm_text="仍要開啟", cancel_text="取消離開",
            confirm_danger=True, default_confirm=False,
            informative="空間不足可能導致儲存、備份失敗，且錯誤可能無法留下紀錄。\n"
                        "建議清理磁碟空間後再開啟。"):
        return 0

    # ── APP 層軟性互斥：開啟時偵測是否已有人在用（純勸導，不擋 DB）──
    from datetime import datetime as _dt
    from lib import app_lock as _lock
    _lock_path = _lock.lock_file_path(db_path)
    _machine, _user, _pid = _lock.current_identity()
    _opened_iso = _dt.now().isoformat(timespec="seconds")

    _existing = _lock.read_lock(_lock_path)
    if _existing and not _lock.is_stale(
            _existing.get("heartbeat", ""), _dt.now().isoformat(timespec="seconds")):
        _who = _existing.get("user") or "其他使用者"
        _mc = _existing.get("machine") or "其他電腦"
        _since = (_existing.get("opened") or "").replace("T", " ")[:16]
        # 自動關閉分鐘數撈 DB（idle_close_min，可設定；勿寫死）；設 0＝停用則不顯示該句
        from lib.db_utils import getIdleTimeoutsMs as _getIdleMs
        _close_min = _getIdleMs(db_path)[1] / 60000
        _idle_info = (f"\n開啟後若閒置約 {_close_min:g} 分鐘，程式將自動關閉。"
                      if _close_min > 0 else "")
        if not _confirmBox(
                "系統使用中",
                f"{_who}（電腦 {_mc}）自 {_since} 起正在使用本系統。",
                confirm_text="仍要開啟", cancel_text="取消離開",
                confirm_danger=True, default_confirm=False,
                informative="多人同時編輯可能造成資料毀損，建議稍後再開。" + _idle_info):
            return 0

    # 寫入自己的鎖檔並啟動心跳；正常結束時清掉（含閒置自動關）。
    _lock.write_lock(_lock_path, _machine, _user, _opened_iso,
                     _dt.now().isoformat(timespec="seconds"), _pid)

    # ── 資料庫損毀早期偵測（quick_check）＋平時自動備份 ──
    # ⚠️ 業界慣例：先驗完整性、再做結構遷移（ensureSchema）——
    #   任何 DDL 寫入都以「檔案結構健康」為前提；對已 malformed 的檔做 CREATE/ALTER，
    #   最壞情況會改寫部分頁面、增加後續搶救難度。
    # ⚠️ 檢查亦在備份「之前」：DB 若已損毀仍去備份，會把壞檔輪替進 GFS、擠掉還好的
    #   舊備份。偵測到損毀即「跳過當日備份」（保住好備份），並在載入之前跳開機救援
    #   對話框讓使用者還原——「備份還原」子頁在程式內，DB 壞到開不了時進不去，故把
    #   還原路徑前移到此。不論還原與否都不繼續載入壞 DB（硬繼續只會在載入階段二次崩潰）。
    from lib import db_backup as _backup
    if not _backup.quick_check(db_path) or not _backup.deep_check_if_due(db_path):
        return handleCorruptDb(profile, db_path)

    # ── 冪等確保附加式結構（建表／加欄，只增不改；失敗不擋開程式）──
    from lib import db_schema as _schema
    _schema.ensureSchema(db_path)

    # ── 平時自動備份（GFS 輪替，純靜默）──
    from lib.db_utils import getBackupSecondDir as _getBackupSecondDir
    from lib.db_utils import getBackupConnectTimeout as _getBackupConnectTimeout
    _second = _getBackupSecondDir(db_path)
    _backup.run_auto_backup(db_path, extra_dirs=[_second] if _second else None,
                            connect_timeout=_getBackupConnectTimeout(db_path))

    def _heartbeat():
        _lock.write_lock(_lock_path, _machine, _user, _opened_iso,
                         _dt.now().isoformat(timespec="seconds"), _pid)

    _hb_timer = QTimer()
    _hb_timer.timeout.connect(_heartbeat)
    _hb_timer.start(_lock.HEARTBEAT_MS)

    # 清鎖檔：aboutToQuit 蓋正常關窗/自動關閉；atexit 補蓋 sys.exit（主選單離開、
    # 建表失敗）等不經 Qt quit 的路徑。當機/斷電兩者皆蓋不到，靠心跳失效自癒。
    def _cleanup_lock():
        _lock.remove_lock(_lock_path, machine=_machine, pid=_pid)
    app.aboutToQuit.connect(_cleanup_lock)
    import atexit
    atexit.register(_cleanup_lock)

    from lib.loading_screen import LoadingScreen

    # _refs 持有 menu / loading / mgr 引用，防止被 GC 回收導致閃退
    _refs = []

    def _on_data_ready(results):
        # 進度條期間就把整個主視窗建好（含三表建表）；建完才出主選單，選完秒進。
        mgr = _buildDocumentManagerOrExit(loading, results, profile, _cleanup_lock)
        _refs.append(mgr)
        loading.finishAndClose()
        if not (hasattr(mgr, 'window') and mgr.window):
            # 仍在 Qt callback 內：這裡的結束語意本就是「直接終止行程」而非把
            # 值往上傳回 runApplication 的呼叫端，保留 sys.exit 不改行為。
            sys.exit(1)
        mgr.window.setWindowIcon(QIcon(icon_path))

        # 一切就緒後才顯示主選單，使用者選功能後直接切到該頁
        menu = MainMenu(profile=profile, tab_index_by_key=mgr.tab_index_by_key)
        _refs.append(menu)
        # 打包版偶爾因 Windows 前景鎖，主選單被壓到別的視窗後面：
        # exec() 進事件迴圈、dialog 顯示後立刻清最小化狀態並搶到最前。
        def _bringMenuFront():
            w = menu.ui
            w.setWindowState((w.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
            w.raise_()
            w.activateWindow()
        QTimer.singleShot(0, _bringMenuFront)
        if menu.ui.exec() != QDialog.Accepted or not menu.selected_tab_key:
            # 仍在 Qt callback 內，保留既有 sys.exit 結束語意（見上方註解）。
            sys.exit(0)
        _startup_index = mgr.tab_widget.currentIndex()
        mgr.requestTab(menu.selected_tab_key)
        if mgr.tab_widget.currentIndex() == _startup_index:
            # 選到既有 current index（通常是 Tab0）時，Qt 不會送 currentChanged；
            # 補跑一次切頁後處理，讓開窗後的欄寬與焦點初始化不缺席。
            mgr._onTabChanged(_startup_index)

        # 開窗前先依「實際可用桌面範圍」（已扣工作列）收斂視窗尺寸／位置，
        # 避免縮放倍率、螢幕解析度或投影機造成視窗一開就超出畫面。
        # 用 primaryScreen()：此時 mgr.window 尚未 show()，視窗尚未 realize，
        # 不依賴（可能還沒建立好的）winId／實際顯示監視器；本程式從不記憶或
        # 搬動視窗到特定螢幕，開窗一律以主螢幕呈現，故用 primaryScreen() 在
        # 這個時間點最穩定可靠。純收斂邏輯見 lib/window_geometry.py。
        from lib.window_geometry import apply_startup_geometry
        apply_startup_geometry(mgr.window, QApplication.primaryScreen())

        mgr.window.show()

    def _on_load_failed(exc_type, exc_value):
        # 背景載入執行緒例外（如磁碟空間不足）：乾淨顯示訊息再結束，不讓程式悶死無聲消失。
        from lib.db_utils import friendlyErrorMessage as _friendly
        logging.error("".join(traceback.format_exception(exc_type, exc_value, exc_value.__traceback__)))
        from ui_utils import msgCritical as _msgCritical
        loading.finishAndClose()
        _msgCritical("系統錯誤", _friendly(exc_type, exc_value))
        # 仍在 Qt callback 內，保留既有 sys.exit 結束語意（見上方註解）。
        sys.exit(1)

    # 預熱模組由 profile 決定：各 profile 只打包自己的分頁，寫死完整版三頁會讓
    # 獨立版打包後在載入階段 ImportError（見 lib/loading_screen.py 內註解）。
    _preheat = tuple(TAB_CLASSES[k][0] for k in profile.preheat_keys
                     if k in TAB_CLASSES)
    loading = LoadingScreen(db_path, browse_preload_keys=profile.preload_keys,
                            preheat_modules=_preheat,
                            banner_path=profile.banner_path,
                            product_name=profile.product_name)
    _refs.append(loading)
    loading.dataReady.connect(_on_data_ready)
    loading.loadFailed.connect(_on_load_failed)
    loading.show()
    # 開機前景：LOADING 已不掛 always-on-top（否則會壓住載入/建表階段的錯誤 modal），
    # 改以 raise_()+activateWindow() 拉到最前（比照主選單前景鎖，見 DEVELOPER §1）。
    loading.raise_()
    loading.activateWindow()

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(runApplication(FULL_PROFILE))
