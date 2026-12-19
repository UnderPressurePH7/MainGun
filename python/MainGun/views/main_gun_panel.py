import json

import BigWorld
import Keys

try:
    import GUI
except Exception:
    GUI = None

try:
    from gui import g_guiResetters
except Exception:
    g_guiResetters = None

from ..battle_state_events import g_battleStateEvents
from ..settings import g_configFile, getTranslation
from ..utils import logger, cancelCallbackSafe as _cancelCallbackSafe, screenResolution as _screenResolution, cursorPixels as _cursorPixels

try:
    from frameworks.wulf import ViewFlags, ViewModel, ViewSettings, WindowFlags, WindowLayer, WindowStatus
    from gui.impl.gen import R
    from gui.impl.gui_decorators import args2params
    from gui.impl.pub import ViewImpl, WindowImpl
    from helpers import dependency
    from skeletons.gui.impl import IGuiLoader
    # Declared natively in res/gui/gen_resources/me.under_pressure.maingun.json (WoT 2.4.1+)
    _GF_LAYOUT = R.mods.under_pressure.maingun.views.MainGunBattle
    _GF_OK = True
except Exception:
    logger.exception('[MainGunPanel] Gameface API unavailable; UI disabled')
    ViewFlags = ViewModel = ViewSettings = WindowFlags = WindowLayer = WindowStatus = None
    ViewImpl = WindowImpl = args2params = None
    dependency = IGuiLoader = None
    _GF_LAYOUT = None
    _GF_OK = False

VIEW_NAME = 'MainGunBattle'
BOUNDARY_GAP = 0
MIN_VIEW_SIZE = 8
DRAG_THRESHOLD = 20
DRAG_TICK_ACTIVE = 0.0
DRAG_TICK_ARMED = 0.05
DRAG_TICK_IDLE = 0.25
SCALE_SETTLE_DELAY = 0.15
SCALE_SETTLE_LIMIT = 20


if _GF_OK:

    class _MainGunPanelModel(ViewModel):

        def __init__(self, payload):
            self._payload = payload
            super(_MainGunPanelModel, self).__init__(properties=1, commands=3)

        def _initialize(self):
            super(_MainGunPanelModel, self)._initialize()
            self._addStringProperty('payload', self._payload)
            self.onReady = self._addCommand('onReady')
            self.onDebug = self._addCommand('onDebug')
            self.onCmd = self._addCommand('onCmd')

        def setPayload(self, value):
            self._setString(0, value)

    class _MainGunPanelViewImpl(ViewImpl):

        def __init__(self, owner):
            self._owner = owner
            model = _MainGunPanelModel(owner.buildPayload())
            self._ownModel = model
            settings = ViewSettings(layoutID=_GF_LAYOUT(), flags=ViewFlags.VIEW, model=model)
            super(_MainGunPanelViewImpl, self).__init__(settings)
            owner._onViewCreated(model)

        def _getEvents(self):
            model = self.getViewModel()
            return (
                (model.onReady, self._onReady),
                (model.onDebug, self._onDebug),
                (model.onCmd, self._onCmd),
            )

        def _onReady(self, *args):
            self._owner._onReady()

        @args2params(str)
        def _onDebug(self, message):
            logger.debug('[MainGunPanel] JS: %s', message)

        @args2params(str, str)
        def _onCmd(self, name, value):
            try:
                self._owner._handleCommand(name, value)
            except Exception:
                logger.exception('[MainGunPanel] command %s failed', name)

        def _finalize(self):
            owner = self._owner
            model = self._ownModel
            super(_MainGunPanelViewImpl, self)._finalize()
            owner._onViewFinalized(model)

    class _MainGunPanelWindow(WindowImpl):

        def __init__(self, content, parent):
            super(_MainGunPanelWindow, self).__init__(WindowFlags.WINDOW, content=content, layer=getattr(WindowLayer, 'WINDOW', WindowLayer.OVERLAY), name=VIEW_NAME, parent=parent)

        def _onReady(self):
            self.show(focus=False)


class MainGunPanel(object):

    def __init__(self):
        self._window = None
        self._model = None
        self._nativeReady = False
        self._token = 0
        self._active = False
        self._isVisible = False
        self._extendedInfo = False
        self._displayMode = g_configFile.displayMode
        self._state = self._defaultState()
        self._offset = list(g_configFile.panelOffset)
        self._lastSavedOffset = tuple(self._offset)
        self._position = [0, 0]
        self._positionChanged = False
        self._modeSavePending = False
        self._scaleFactor = 1.0
        self._size = (180, 26)
        self._panelSize = (180, 26)
        self._guiResetterBound = False
        self._resizeCallbackID = None
        self._viewSizeSyncCallbackID = None
        self._windowCallbackID = None
        self._settleCallbackID = None
        self._settleChecks = 0
        self._lastScale = None
        self._movedSample = None
        self._dragCallbackID = None
        self._dragging = False
        self._mouseWasDown = False
        self._cursorArmed = False
        self._dragStartCursor = None
        self._dragStartPosition = None
        self._lastPayload = None

    @staticmethod
    def _defaultState():
        return {
            'remaining': 0,
            'mainGunObtained': False,
            'playerDead': False,
            'failed': False
        }

    def onBattleStart(self):
        if self._active:
            return
        self._active = True
        self._nativeReady = False
        self._calculateScaleFactor()
        self._syncPositionFromOffset()
        self._isVisible = g_battleStateEvents.visible
        self._extendedInfo = g_battleStateEvents.extendedInfo
        g_battleStateEvents.onGUIVisibility += self._onGUIVisibilityChanged
        g_battleStateEvents.onScaleChanged += self._onInterfaceScaleChanged
        g_battleStateEvents.onExtendedInfo += self._onExtendedInfoChanged
        g_battleStateEvents.onBattleClosed += self._onBattleClosed
        self._ensureWindow()
        logger.debug('[MainGunPanel] Battle started')

    def _onBattleClosed(self):
        self.onBattleEnd()

    def onBattleEnd(self):
        if not self._active:
            return
        self._active = False
        try:
            g_battleStateEvents.onGUIVisibility -= self._onGUIVisibilityChanged
            g_battleStateEvents.onScaleChanged -= self._onInterfaceScaleChanged
            g_battleStateEvents.onExtendedInfo -= self._onExtendedInfoChanged
            g_battleStateEvents.onBattleClosed -= self._onBattleClosed
        except Exception:
            pass
        self._stopDragTicker()
        self._unbindGuiResetter()
        self._cancelViewCallbacks()
        self._savePositionIfChanged()
        self._retryModeSave()
        self._dropWindow()
        self._state = self._defaultState()
        self._isVisible = False
        self._extendedInfo = False
        logger.debug('[MainGunPanel] Battle ended')

    def updateState(self, state):
        if state:
            self._state.update(state)
            if self._active:
                self.publish()

    def destroy(self):
        self.onBattleEnd()

    def buildPayload(self):
        payload = {
            'visible': bool(self._isVisible),
            'extendedInfo': bool(self._extendedInfo),
            'displayMode': int(self._displayMode),
            'scale': self._scaleFactor,
            'state': self._state,
            'l10n': {'mainGun': getTranslation('mainGun')},
        }
        return json.dumps(payload, ensure_ascii=False)

    def _onViewCreated(self, model):
        self._model = model
        self._lastPayload = None

    def publish(self):
        if self._model is None:
            return
        payload = self.buildPayload()
        if payload == self._lastPayload:
            return
        try:
            with self._model.transaction() as model:
                model.setPayload(payload)
        except Exception:
            logger.exception('[MainGunPanel] payload publish failed')
            return
        self._lastPayload = payload

    def _onReady(self, *args):
        if not self._active:
            return
        self._nativeReady = True
        self.publish()
        self._syncPositionFromOffset()
        self._move()
        self._startDragTicker()
        self._bindGuiResetter()

    def _onViewFinalized(self, model=None):
        if model is not None and self._model is not None and model is not self._model:
            logger.debug('[MainGunPanel] stale view finalize ignored')
            return
        self._window = None
        self._model = None
        self._lastPayload = None
        self._nativeReady = False
        self._token += 1
        self._stopDragTicker()
        self._unbindGuiResetter()
        self._cancelViewCallbacks()
        if self._active:
            self._windowCallbackID = BigWorld.callback(0.1, self._ensureWindow)

    def _ensureWindow(self):
        self._windowCallbackID = None
        if not self._active or self._window is not None:
            return
        if not _GF_OK:
            return
        if _GF_LAYOUT() < 0:
            logger.error('[MainGunPanel] layout MainGunBattle is not registered (gen_resources missing?)')
            return
        self._token += 1
        self._loadWindow(self._token)

    def _loadWindow(self, token, retry=0):
        self._windowCallbackID = None
        if token != self._token or not self._active:
            return
        try:
            parent = dependency.instance(IGuiLoader).windowsManager.getMainWindow()
        except Exception:
            parent = None
        if parent is None or parent.proxy is None or parent.windowStatus != WindowStatus.LOADED:
            if retry < 100:
                self._windowCallbackID = BigWorld.callback(
                    0.1, lambda: self._loadWindow(token, retry + 1))
            else:
                logger.error('[MainGunPanel] main Wulf window never became ready')
            return
        try:
            self._window = _MainGunPanelWindow(_MainGunPanelViewImpl(self), parent)
            self._window.load()
            logger.debug('[MainGunPanel] Gameface window loading')
        except Exception:
            logger.exception('[MainGunPanel] Failed to load Gameface window')
            self._window = None
            self._model = None
            self._lastPayload = None

    def _dropWindow(self):
        self._token += 1
        if self._window is not None:
            try:
                self._window.destroy()
            except Exception:
                pass
            self._window = None
        self._model = None
        self._lastPayload = None
        self._nativeReady = False
        self._lastScale = None
        self._movedSample = None

    def _move(self):
        if self._window is None or not self._nativeReady:
            return
        self._clampPosition()
        scaleX, scaleY = self._windowScale()
        self._movedSample = self._scaleSample()
        try:
            self._window.move(int(round(self._position[0] / scaleX)), int(round(self._position[1] / scaleY)))
        except Exception:
            pass

    def _scaleSample(self):
        if self._window is None:
            return None
        try:
            nativeW, nativeH = self._window.size[:2]
        except Exception:
            return None
        return (int(nativeW), int(nativeH), int(self._size[0]), int(self._size[1]))

    def _windowScale(self):
        # a sample read while the game and the page are still applying a new interface scale can be
        # half-updated: fall back to the last good scale instead of 1.0, and let _scheduleScaleSettle
        # move the window again once the sizes stop changing
        fallback = self._lastScale or (1.0, 1.0)
        if self._window is None:
            return fallback
        try:
            nativeW, nativeH = self._window.size[:2]
            nativeW = float(nativeW)
            nativeH = float(nativeH)
        except Exception:
            return fallback
        viewW, viewH = self._size
        if nativeW <= 10 or nativeH <= 10 or viewW <= 10 or viewH <= 10:
            return fallback
        scaleW = float(viewW) / nativeW
        scaleH = float(viewH) / nativeH
        if abs(scaleW - scaleH) > 0.1 or not 0.4 <= scaleW <= 4.0:
            return fallback
        self._lastScale = (scaleW, scaleH)
        return self._lastScale

    def _scheduleScaleSettle(self, restart=False):
        # after an interface scale change the window's native size and the page's size are updated at
        # different moments; the window is placed again until a re-read gives the sizes it was last
        # moved with, otherwise it could stay where a half-updated sample put it while the drag
        # hit-test (_isCursorOver) keeps using the intended position
        if restart:
            self._settleChecks = 0
        if self._settleCallbackID is not None or self._settleChecks >= SCALE_SETTLE_LIMIT:
            return
        self._settleChecks += 1
        self._settleCallbackID = BigWorld.callback(SCALE_SETTLE_DELAY, self._scaleSettle)

    def _scaleSettle(self):
        self._settleCallbackID = None
        if not self._active or self._window is None or not self._nativeReady:
            return
        if self._scaleSample() == self._movedSample:
            return
        self._syncPositionAndMove()
        self._scheduleScaleSettle()

    def _syncPositionFromOffset(self):
        screenWidth, screenHeight = _screenResolution()
        offsetX, offsetY = self._offset[0], self._offset[1]
        self._position[0] = int(offsetX if offsetX >= 0 else screenWidth + offsetX)
        self._position[1] = int(offsetY if offsetY >= 0 else screenHeight + offsetY)
        self._clampPosition()

    def _syncOffsetFromPosition(self):
        screenWidth, screenHeight = _screenResolution()
        xPos, yPos = int(self._position[0]), int(self._position[1])
        width, height = self._size
        offsetX = xPos if (xPos + width * 0.5) < screenWidth * 0.5 else xPos - screenWidth
        offsetY = yPos if (yPos + height * 0.5) < screenHeight * 0.5 else yPos - screenHeight
        self._offset = [int(offsetX), int(offsetY)]

    def _clampPosition(self):
        screenWidth, screenHeight = _screenResolution()
        width, height = self._size
        maxX = max(BOUNDARY_GAP, screenWidth - width - BOUNDARY_GAP)
        maxY = max(BOUNDARY_GAP, screenHeight - height - BOUNDARY_GAP)
        self._position[0] = max(BOUNDARY_GAP, min(int(self._position[0]), maxX))
        self._position[1] = max(BOUNDARY_GAP, min(int(self._position[1]), maxY))

    def _setPosition(self, xPos, yPos):
        oldPosition = tuple(self._position)
        self._position[0] = int(round(xPos))
        self._position[1] = int(round(yPos))
        self._clampPosition()
        if tuple(self._position) != oldPosition:
            self._positionChanged = True
            self._move()

    def _handleCommand(self, name, value):
        if name == 'onModeChanged':
            try:
                displayMode = int(value)
            except Exception:
                return
            if displayMode not in (1, 2) or displayMode == self._displayMode:
                return
            self._displayMode = displayMode
            g_configFile.displayMode = displayMode
            # A failed write is retried when the battle ends.
            self._modeSavePending = not g_configFile.save()
            self.publish()
            logger.debug('[MainGunPanel] Display mode changed: %s', displayMode)
        elif name == 'onSize':
            try:
                parts = str(value).split('x')
                width = max(1, int(float(parts[0])))
                height = max(1, int(float(parts[1])))
                panelWidth = max(1, int(float(parts[2]))) if len(parts) > 2 else width
                panelHeight = max(1, int(float(parts[3]))) if len(parts) > 3 else height
            except Exception:
                return
            if min(width, height, panelWidth, panelHeight) < MIN_VIEW_SIZE:
                logger.debug('[MainGunPanel] collapsed view size ignored: %s', value)
                return
            sizeChanged = (width, height) != tuple(self._size) or (panelWidth, panelHeight) != tuple(self._panelSize)
            if sizeChanged:
                self._size = (width, height)
                self._panelSize = (panelWidth, panelHeight)
                _cancelCallbackSafe(self._viewSizeSyncCallbackID)
                self._viewSizeSyncCallbackID = BigWorld.callback(0.0, self._syncAfterViewSize)

    def _syncAfterViewSize(self):
        self._viewSizeSyncCallbackID = None
        self._syncPositionAndMove()
        self._scheduleScaleSettle(restart=True)

    def _syncPositionAndMove(self):
        if not self._active or self._window is None:
            return
        if not self._dragging:
            self._syncPositionFromOffset()
        self._move()

    def _cancelViewCallbacks(self):
        for name in ('_viewSizeSyncCallbackID', '_windowCallbackID', '_resizeCallbackID', '_settleCallbackID'):
            _cancelCallbackSafe(getattr(self, name))
            setattr(self, name, None)

    def _bindGuiResetter(self):
        if self._guiResetterBound or g_guiResetters is None:
            return
        try:
            g_guiResetters.add(self._onScreenResize)
            self._guiResetterBound = True
        except Exception:
            pass

    def _unbindGuiResetter(self):
        if not self._guiResetterBound:
            return
        try:
            g_guiResetters.discard(self._onScreenResize)
        except Exception:
            pass
        self._guiResetterBound = False

    def _onScreenResize(self, *args):
        if not self._active or self._window is None:
            return
        self._syncPositionAndMove()
        _cancelCallbackSafe(self._resizeCallbackID)
        self._resizeCallbackID = BigWorld.callback(0.2, self._resizeResync)

    def _resizeResync(self):
        self._resizeCallbackID = None
        self._syncPositionAndMove()

    def _startDragTicker(self):
        if self._dragCallbackID is None:
            self._dragCallbackID = BigWorld.callback(self._dragTickDelay(), self._updateDragState)

    def _stopDragTicker(self):
        _cancelCallbackSafe(self._dragCallbackID)
        self._dragCallbackID = None
        self._dragging = False
        self._mouseWasDown = False
        self._cursorArmed = False
        self._dragStartCursor = None
        self._dragStartPosition = None

    def _dragTickDelay(self):
        if self._dragging:
            return DRAG_TICK_ACTIVE
        return DRAG_TICK_ARMED if self._cursorArmed else DRAG_TICK_IDLE

    def _updateDragState(self):
        self._dragCallbackID = None
        if self._active and self._window is not None:
            self._handleMouseDrag()
            self._dragCallbackID = BigWorld.callback(self._dragTickDelay(), self._updateDragState)

    def _handleMouseDrag(self):
        if GUI is None:
            self._cursorArmed = False
            return
        cursor = GUI.mcursor()
        mouseDown = BigWorld.isKeyDown(Keys.KEY_LEFTMOUSE)
        usable = bool(cursor.visible and cursor.inWindow and cursor.inFocus and self._isVisible)
        self._cursorArmed = usable
        if not usable:
            if self._dragging:
                self._finishDrag()
            self._dragging = False
            self._mouseWasDown = False
            return
        if not ((mouseDown and not self._mouseWasDown) or self._dragging):
            self._mouseWasDown = mouseDown
            return
        cursorPos = _cursorPixels(cursor)
        if mouseDown and not self._mouseWasDown and self._isCursorOver(cursorPos):
            self._dragging = True
            self._dragStartCursor = cursorPos
            self._dragStartPosition = tuple(self._position)
        elif not mouseDown:
            if self._dragging:
                self._finishDrag()
            self._dragging = False
        if self._dragging and self._dragStartCursor is not None and self._dragStartPosition is not None:
            dx = cursorPos[0] - self._dragStartCursor[0]
            dy = cursorPos[1] - self._dragStartCursor[1]
            if dx * dx + dy * dy >= DRAG_THRESHOLD * DRAG_THRESHOLD:
                self._setPosition(self._dragStartPosition[0] + dx, self._dragStartPosition[1] + dy)
        self._mouseWasDown = mouseDown

    def _finishDrag(self):
        self._dragging = False
        self._savePositionIfChanged()

    def _isCursorOver(self, cursorPos):
        if not self._isVisible:
            return False
        left, top = self._position[0], self._position[1]
        width, height = self._panelSize
        return left <= cursorPos[0] <= left + width and top <= cursorPos[1] <= top + height

    def _onGUIVisibilityChanged(self, isVisible):
        if self._active:
            self._isVisible = bool(isVisible)
            self.publish()

    def _onInterfaceScaleChanged(self, scale):
        if self._active:
            self._calculateScaleFactor()
            self.publish()
            self._syncPositionFromOffset()
            self._move()
            self._scheduleScaleSettle(restart=True)

    def _onExtendedInfoChanged(self, isDown):
        if self._active:
            self._extendedInfo = bool(isDown)
            self.publish()

    def _calculateScaleFactor(self):
        try:
            self._scaleFactor = g_battleStateEvents.interfaceScale if g_battleStateEvents.interfaceScale > 0 else 1.0
        except Exception:
            self._scaleFactor = 1.0

    def _savePositionIfChanged(self):
        if not self._positionChanged:
            return
        self._syncOffsetFromPosition()
        current = tuple(self._offset)
        if current != self._lastSavedOffset:
            g_configFile.panelOffset = list(self._offset)
            if not g_configFile.save():
                logger.warning('[MainGunPanel] Position not saved, will retry')
                return
            self._lastSavedOffset = current
            self._modeSavePending = False
            logger.debug('[MainGunPanel] Position saved: offset=(%s, %s)', self._offset[0], self._offset[1])
        self._positionChanged = False

    def _retryModeSave(self):
        if self._modeSavePending:
            self._modeSavePending = not g_configFile.save()
