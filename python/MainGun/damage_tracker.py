import math
import weakref

import BigWorld
import constants
from PlayerEvents import g_playerEvents
from gui.battle_control.battle_constants import FEEDBACK_EVENT_ID

try:
    from gui.battle_control.battle_constants import PERSONAL_EFFICIENCY_TYPE
except ImportError:
    PERSONAL_EFFICIENCY_TYPE = None

from .utils import logger, cancelCallbackSafe


MIN_GUN_DAMAGE = 1000
DAMAGE_RATE = 0.2
ATTACH_RETRY_DELAY = 0.5
ATTACH_MAX_ATTEMPTS = 20

_VEHICLE_HEALTH_EVENT = getattr(FEEDBACK_EVENT_ID, 'VEHICLE_HEALTH', None)

try:
    _SHOT_REASON = constants.ATTACK_REASON_INDICES[constants.ATTACK_REASON.SHOT]
except Exception:
    _SHOT_REASON = None

try:
    _BATTLE_PERIOD = constants.ARENA_PERIOD.BATTLE
except Exception:
    _BATTLE_PERIOD = None


def _scheduleWeak(owner, delay, methodName, session):
    ref = weakref.ref(owner)

    def _fire():
        target = ref()
        if target is None or target._session != session:
            return
        getattr(target, methodName)()

    return BigWorld.callback(delay, _fire)


def _toInt(value, default=None):
    try:
        return int(value)
    except Exception:
        return default


class DamageTracker(object):

    def __init__(self, panel):
        self._panel = panel
        self._started = False
        self._totalEnemiesHP = 0
        self._enemiesHP = 0
        self._unknownEnemies = 0
        self._baseNeed = 0
        self._need = 0
        self._current = 0
        self._feedbackDamage = 0
        self._efficiencyDamage = 0
        self._playerVehicleID = None
        self._playerTeam = None
        self._arenaUniqueID = None
        self._healthMap = {}
        self._preKillHP = {}
        self._pendingEcho = {}
        self._damageByVehicle = {}
        self._topCompetitorValue = 0
        self._historyIncomplete = False
        self._allyShot = False
        self._carry = None
        self._feedbackCtrl = None
        self._feedbackHooked = False
        self._vehicleFeedbackCtrl = None
        self._vehicleFeedbackHooked = False
        self._efficiencyCtrl = None
        self._efficiencyHooked = False
        self._startCallbackID = None
        self._attachCallbackID = None
        self._publishCallbackID = None
        self._attachAttempts = 0
        self._attachGaveUp = False
        self._stateDirty = False
        self._session = 0
        self._playerDead = False
        self._arena = None
        self._healthHooked = False
        self._killHooked = False
        self._vehicleListHooked = False
        self._vehicleListEvents = []
        self._lastPublished = None
        self._resetState()

    def _resetState(self):
        self._started = False
        self._totalEnemiesHP = 0
        self._enemiesHP = 0
        self._unknownEnemies = 0
        self._baseNeed = 0
        self._need = 0
        self._current = 0
        self._feedbackDamage = 0
        self._efficiencyDamage = 0
        self._playerVehicleID = None
        self._playerTeam = None
        self._arenaUniqueID = None
        self._healthMap = {}
        self._preKillHP = {}
        self._pendingEcho = {}
        self._damageByVehicle = {}
        self._topCompetitorValue = 0
        self._historyIncomplete = False
        self._allyShot = False
        self._playerDead = False
        self._lastPublished = None
        self._attachAttempts = 0
        self._attachGaveUp = False
        self._stateDirty = False

    def start(self):
        if self._started or self._startCallbackID is not None:
            return
        self._tryStartBattle(0)

    def stop(self):
        self._session += 1
        self._cancelCallbacks()
        self._detachFeedback()
        self._detachVehicleFeedback()
        self._detachEfficiency()
        self._detachArenaEvents()
        if self._started:
            self._saveCarry()
            self._panel.onBattleEnd()
        self._resetState()

    def destroy(self):
        self.stop()
        self._carry = None

    def _cancelCallbacks(self):
        cancelCallbackSafe(self._startCallbackID)
        cancelCallbackSafe(self._attachCallbackID)
        cancelCallbackSafe(self._publishCallbackID)
        self._startCallbackID = None
        self._attachCallbackID = None
        self._publishCallbackID = None

    def _saveCarry(self):
        if self._arenaUniqueID is None:
            self._carry = None
            return
        self._carry = {
            'arenaUniqueID': self._arenaUniqueID,
            'damageByVehicle': dict(self._damageByVehicle),
            'allyShot': self._allyShot
        }

    def _restoreCarry(self):
        carry, self._carry = self._carry, None
        if carry is None or self._arenaUniqueID is None:
            return False
        if carry.get('arenaUniqueID') != self._arenaUniqueID:
            return False
        self._damageByVehicle = dict(carry.get('damageByVehicle') or {})
        self._topCompetitorValue = max([0] + self._damageByVehicle.values())
        self._allyShot = bool(carry.get('allyShot'))
        return True

    def _tryStartBattle(self, attempt):
        cancelCallbackSafe(self._startCallbackID)
        self._startCallbackID = None
        allowed = self._isAllowedBattle()
        if allowed is False:
            logger.debug('[MainGun] battle skipped: only random battles are supported')
            return
        if allowed is True and self._startBattleImpl():
            return
        if attempt < 19:
            self._startCallbackID = BigWorld.callback(0.5, lambda: self._tryStartBattle(attempt + 1))
        else:
            logger.warning('[MainGun] battle start failed after 20 attempts (arena/player context unavailable)')

    def _startBattleImpl(self):
        self._session += 1
        cancelCallbackSafe(self._publishCallbackID)
        cancelCallbackSafe(self._attachCallbackID)
        self._publishCallbackID = None
        self._attachCallbackID = None
        self._resetState()
        self._captureContext()
        if self._playerVehicleID is None or self._playerTeam is None:
            return False
        totalEnemiesHP, _complete = self._calcTotalEnemiesHP()
        if totalEnemiesHP <= 0:
            return False
        self._totalEnemiesHP = totalEnemiesHP
        self._baseNeed = self._computeNeed(totalEnemiesHP)
        self._need = self._baseNeed
        restored = self._restoreCarry()
        self._initHealthMap()
        if restored or self._battleAlreadyInProgress():
            self._historyIncomplete = True
        self._playerDead = self._isVehicleDead(self._playerVehicleID)
        self._updateGunScore()
        self._started = True
        self._panel.onBattleStart()
        missing = self._ensureSubscriptions()
        if missing:
            self._scheduleAttachRetry()
        self._publishState()
        logger.info(
            '[MainGun] battle started: enemyHP=%d need=%d incomplete=%s',
            self._totalEnemiesHP,
            self._need,
            self._historyIncomplete
        )
        return True

    def _battleAlreadyInProgress(self):
        """True when the tracker joins a battle whose earlier events it never saw."""
        for vehicleID, data in self._vehicleItems():
            vehicleID = _toInt(vehicleID)
            if vehicleID is None:
                continue
            if self._vehicleDataGet(data, 'isAlive', True) is False:
                return True
            hp = self._healthMap.get(vehicleID)
            maxHP = self._maxHealthOf(data)
            if hp is not None and maxHP is not None and hp < maxHP:
                return True
        return False

    def _ensureSubscriptions(self):
        if not self._feedbackHooked:
            self._attachFeedback()
        if not self._vehicleFeedbackHooked:
            self._attachVehicleFeedback()
        if not self._efficiencyHooked:
            self._attachEfficiency()
        if not (self._healthHooked and self._killHooked and self._vehicleListHooked):
            self._attachArenaEvents()
        missing = []
        if not self._feedbackHooked:
            missing.append('feedback')
        if not self._vehicleFeedbackHooked and _VEHICLE_HEALTH_EVENT is not None:
            missing.append('feedback.onVehicleFeedbackReceived')
        if not self._efficiencyHooked and PERSONAL_EFFICIENCY_TYPE is not None:
            missing.append('personalEfficiencyCtrl')
        if not self._healthHooked:
            missing.append('arena.onVehicleHealthChanged')
        if not self._killHooked:
            missing.append('arena.onVehicleKilled')
        if not self._vehicleListHooked:
            missing.append('arena vehicle list events')
        return missing

    def _scheduleAttachRetry(self):
        if self._attachCallbackID is not None or self._attachGaveUp:
            return
        if not self._started:
            return
        self._attachCallbackID = _scheduleWeak(
            self, ATTACH_RETRY_DELAY, '_onAttachRetry', self._session)

    def _onAttachRetry(self):
        self._attachCallbackID = None
        if not self._started:
            return
        missing = self._ensureSubscriptions()
        if not missing:
            self._attachAttempts = 0
            logger.debug('[MainGun] all event sources attached')
            return
        self._attachAttempts += 1
        if self._attachAttempts >= ATTACH_MAX_ATTEMPTS:
            self._attachGaveUp = True
            logger.error(
                '[MainGun] event sources still unavailable after %d attempts: %s',
                self._attachAttempts,
                ', '.join(missing)
            )
            self._invalidate()
            return
        self._scheduleAttachRetry()

    def _isAllowedBattle(self):
        try:
            player = BigWorld.player()
            arena = getattr(player, 'arena', None)
            if arena is None:
                return None
            guiType = getattr(arena, 'guiType', None)
            if guiType is None:
                return None
            randomGuiType = getattr(constants.ARENA_GUI_TYPE, 'RANDOM', None)
            if randomGuiType is None:
                return False
            return guiType == randomGuiType
        except Exception:
            return None

    def _captureContext(self):
        try:
            player = BigWorld.player()
            self._playerVehicleID = getattr(player, 'playerVehicleID', None)
            if self._playerVehicleID is None and hasattr(player, 'getVehicleAttached'):
                vehicle = player.getVehicleAttached()
                self._playerVehicleID = getattr(vehicle, 'id', None)
            self._playerTeam = getattr(player, 'team', None)
            self._arenaUniqueID = getattr(player, 'arenaUniqueID', None)
        except Exception:
            self._playerVehicleID = None
            self._playerTeam = None
            self._arenaUniqueID = None

    def _vehicleItems(self):
        vehicles = self._arenaVehicles()
        try:
            return list(vehicles.iteritems() if hasattr(vehicles, 'iteritems') else vehicles.items())
        except Exception:
            return []

    def _arenaVehicles(self):
        try:
            arena = getattr(BigWorld.player(), 'arena', None)
            return getattr(arena, 'vehicles', {}) if arena is not None else {}
        except Exception:
            return {}

    def _arenaPeriod(self):
        try:
            arena = getattr(BigWorld.player(), 'arena', None)
            return getattr(arena, 'period', None) if arena is not None else None
        except Exception:
            return None

    def _vehicleDataGet(self, data, key, default=None):
        try:
            if hasattr(data, 'get'):
                return data.get(key, default)
            return getattr(data, key, default)
        except Exception:
            return default

    def _vehicleData(self, vehicleID):
        try:
            vehicles = self._arenaVehicles()
            return vehicles.get(int(vehicleID)) if hasattr(vehicles, 'get') else None
        except Exception:
            return None

    def _teamForVehicle(self, vehicleID):
        return self._vehicleDataGet(self._vehicleData(vehicleID), 'team', None)

    def _isVehicleDead(self, vehicleID):
        return self._vehicleDataGet(self._vehicleData(vehicleID), 'isAlive', True) is False

    def _isEnemyVehicle(self, vehicleID):
        team = self._teamForVehicle(vehicleID)
        return team is not None and self._playerTeam is not None and team != self._playerTeam

    def _isAllyVehicle(self, vehicleID):
        team = self._teamForVehicle(vehicleID)
        return team is not None and self._playerTeam is not None and team == self._playerTeam

    def _readHealthField(self, data, keys):
        for key in keys:
            value = self._vehicleDataGet(data, key, None)
            if value is None:
                continue
            try:
                return max(0, int(value))
            except Exception:
                continue
        return None

    def _maxHealthOf(self, data):
        """Maximum HP from arena data, or None when it is not known yet."""
        hp = self._readHealthField(data, ('maxHealth', 'maxHp'))
        if hp is None or hp <= 0:
            return None
        return hp

    def _liveEntityHealth(self, vehicleID):
        try:
            entity = BigWorld.entities.get(int(vehicleID)) if vehicleID is not None else None
            alive = getattr(entity, 'isAlive', None) if entity is not None else None
            if callable(alive):
                alive = alive()
            if entity is not None and alive is not False:
                value = getattr(entity, 'health', None)
                if value is not None:
                    return max(0, int(value))
        except Exception:
            pass
        return None

    def _battleFieldHealth(self, vehicleID):
        try:
            dynamic = getattr(getattr(BigWorld.player(), 'guiSessionProvider', None), 'dynamic', None)
            ctrl = getattr(dynamic, 'battleField', None) if dynamic is not None else None
            if ctrl is None or not hasattr(ctrl, 'getVehicleHealthInfo'):
                return None
            info = ctrl.getVehicleHealthInfo(int(vehicleID))
            if info is None:
                return None
            return max(0, int(info[0]))
        except Exception:
            return None

    def _observedHealth(self, vehicleID, data):
        """Current HP from a live source (entity or battle field), or None."""
        if self._vehicleDataGet(data, 'isAlive', True) is False:
            return 0
        hp = self._liveEntityHealth(vehicleID)
        if hp is None:
            hp = self._battleFieldHealth(vehicleID)
        return hp

    def _initialHealth(self, vehicleID, data, assumeFull=False):
        hp = self._observedHealth(vehicleID, data)
        if hp is not None:
            return hp
        hp = self._readHealthField(data, ('health',))
        if hp is not None:
            return hp
        period = self._arenaPeriod()
        if assumeFull or (_BATTLE_PERIOD is not None and period is not None and period < _BATTLE_PERIOD):
            return self._maxHealthOf(data)
        return None

    def _calcTotalEnemiesHP(self):
        total = 0
        complete = True
        for vehicleID, data in self._vehicleItems():
            team = self._vehicleDataGet(data, 'team', None)
            if team is None or self._playerTeam is None or team == self._playerTeam:
                continue
            maxHP = self._maxHealthOf(data)
            if maxHP is None:
                complete = False
                continue
            total += maxHP
        return total, complete

    def _computeNeed(self, totalEnemiesHP):
        return max(
            MIN_GUN_DAMAGE,
            int(math.ceil(float(totalEnemiesHP) * DAMAGE_RATE))
        )


    def _initHealthMap(self):
        self._healthMap = {}
        self._syncHealthMap()

    def _syncHealthMap(self):
        changed = False
        assumeFull = self._started and not self._historyIncomplete
        for vehicleID, data in self._vehicleItems():
            vehicleID = _toInt(vehicleID)
            if vehicleID is None:
                continue
            oldHP = self._healthMap.get(vehicleID)
            if oldHP is None:
                hp = self._initialHealth(vehicleID, data, assumeFull)
                if hp is None:
                    continue
                self._healthMap[vehicleID] = hp
                changed = True
                continue
            hp = self._observedHealth(vehicleID, data)
            if hp is None or hp == oldHP:
                continue
            if hp < oldHP and self._started:
                self._historyIncomplete = True
            self._healthMap[vehicleID] = hp
            changed = True
        self._recalcEnemiesHP()
        return changed

    def _recalcEnemiesHP(self):
        total = 0
        unknown = 0
        for vehicleID, data in self._vehicleItems():
            team = self._vehicleDataGet(data, 'team', None)
            if team is None or self._playerTeam is None or team == self._playerTeam:
                continue
            hp = self._healthMap.get(_toInt(vehicleID))
            if hp is None:
                if self._vehicleDataGet(data, 'isAlive', True) is not False:
                    unknown += 1
                continue
            total += hp
        self._enemiesHP = total
        self._unknownEnemies = unknown

    def _baselineHealth(self, vehicleID):
        hp = self._healthMap.get(vehicleID)
        if hp == 0 and vehicleID in self._preKillHP:
            return self._preKillHP.pop(vehicleID)
        self._preKillHP.pop(vehicleID, None)
        if hp is None and self._started and not self._historyIncomplete:
            return self._maxHealthOf(self._vehicleData(vehicleID))
        return hp

    def _sameVehicle(self, firstID, secondID):
        try:
            return int(firstID) == int(secondID)
        except Exception:
            return firstID == secondID

    def _updateGunScore(self):
        self._need = max(self._baseNeed, self._topCompetitorValue)

    def _recordPlayerDamage(self, damage):
        try:
            damage = int(damage or 0)
        except Exception:
            damage = 0
        if damage <= 0 or not self._started:
            return
        self._feedbackDamage += damage
        self._syncCurrentDamage()

    def _syncCurrentDamage(self):
        current = max(self._feedbackDamage, self._efficiencyDamage)
        if current != self._current:
            self._current = current
            self._invalidate()

    def _creditDamage(self, attackerID, targetID, damage, reason=None):
        attackerID = _toInt(attackerID)
        damage = _toInt(damage, 0)
        if attackerID is None or attackerID <= 0 or damage <= 0:
            return
        attackerTeam = self._teamForVehicle(attackerID)
        targetTeam = self._teamForVehicle(targetID)
        if attackerTeam is None or targetTeam is None:
            return
        if self._sameVehicle(attackerID, self._playerVehicleID):
            if attackerTeam == targetTeam and not self._sameVehicle(targetID, self._playerVehicleID):
                if _SHOT_REASON is not None and reason == _SHOT_REASON and not self._allyShot:
                    self._allyShot = True
                    logger.info('[MainGun] player shot hit an ally: medal condition broken')
                    self._invalidate()
            return
        if attackerTeam == targetTeam:
            return
        totalDamage = int(self._damageByVehicle.get(attackerID, 0)) + damage
        self._damageByVehicle[attackerID] = totalDamage
        if totalDamage > self._topCompetitorValue:
            self._topCompetitorValue = totalDamage
            self._updateGunScore()
        self._invalidate()

    def _applyAbsoluteHealth(self, targetID, newHealth, attackerID, reason):
        """VEHICLE_HEALTH feedback: absolute HP. It arrives before the arena event."""
        targetID = _toInt(targetID)
        rawHealth = _toInt(newHealth)
        if targetID is None or rawHealth is None:
            return
        newHP = max(0, rawHealth)
        oldHP = self._baselineHealth(targetID)
        self._healthMap[targetID] = newHP
        credited = False
        if oldHP is not None and oldHP > newHP:
            self._creditDamage(attackerID, targetID, oldHP - newHP, reason)
            credited = True
        elif oldHP is None:
            self._historyIncomplete = True
        self._pendingEcho[targetID] = (_toInt(attackerID), credited, oldHP, reason)
        self._recalcEnemiesHP()
        self._invalidate()

    def _applyHealthDelta(self, targetID, attackerID, damage):
        """arena.onVehicleHealthChanged: server-side delta (oldHealth - newHealth)."""
        targetID = _toInt(targetID)
        damage = _toInt(damage, 0)
        if targetID is None or damage <= 0:
            return
        echo = self._pendingEcho.pop(targetID, None)
        if echo is not None:
            if not echo[1]:
                applied = damage if echo[2] is None else min(damage, echo[2])
                self._creditDamage(attackerID, targetID, applied, echo[3])
            return
        oldHP = self._baselineHealth(targetID)
        if oldHP is None:
            applied = damage
            self._historyIncomplete = True
        else:
            applied = min(damage, oldHP)
            self._healthMap[targetID] = max(0, oldHP - damage)
        self._creditDamage(attackerID, targetID, applied)
        self._recalcEnemiesHP()
        self._invalidate()

    def _isHealthShortage(self):
        if self._unknownEnemies > 0:
            return False
        damageLeft = int(self._need) - int(self._current)
        return damageLeft > 0 and int(self._enemiesHP) < damageLeft

    def _isFailed(self):
        return bool(self._playerDead) or bool(self._allyShot) or self._isHealthShortage()

    def _isDataIncomplete(self):
        if self._historyIncomplete or self._unknownEnemies > 0:
            return True
        return not (self._healthHooked or self._vehicleFeedbackHooked)


    def _onVehicleHealthChanged(self, targetID, attackerID, damage):
        if not self._started:
            return
        try:
            self._applyHealthDelta(targetID, attackerID, damage)
        except Exception as e:
            logger.error('[MainGun] vehicle health event failed: %s', e)

    def _onVehicleFeedbackReceived(self, eventID, vehicleID, value):
        if not self._started or _VEHICLE_HEALTH_EVENT is None or eventID != _VEHICLE_HEALTH_EVENT:
            return
        try:
            newHealth, attackerInfo, reason = value[0], value[1], value[2]
            attackerID = getattr(attackerInfo, 'vehicleID', None) if attackerInfo is not None else None
            self._applyAbsoluteHealth(vehicleID, newHealth, attackerID, reason)
        except Exception as e:
            logger.error('[MainGun] vehicle feedback failed: %s', e)

    def _damageFromObj(self, obj):
        if obj is None:
            return 0
        for name in ('damage', 'damageDealt', 'health', 'hp', 'value'):
            try:
                value = obj.get(name) if hasattr(obj, 'get') else getattr(obj, name)
                if value:
                    return int(value)
            except Exception:
                pass
        for name in ('getDamage', 'getHealth', 'getValue'):
            try:
                getter = getattr(obj, name, None)
                if getter is not None:
                    value = getter()
                    if value:
                        return int(value)
            except Exception:
                pass
        if isinstance(obj, (tuple, list)):
            for item in obj:
                value = self._damageFromObj(item)
                if value:
                    return value
        return 0

    def _damageFromFeedbackOne(self, event):
        try:
            if not hasattr(event, 'getType'):
                return 0
            if event.getType() != FEEDBACK_EVENT_ID.PLAYER_DAMAGED_HP_ENEMY:
                return 0
            return max(0, self._damageFromObj(event.getExtra()))
        except Exception:
            return 0

    def _onPlayerFeedbackReceived(self, events):
        if not self._started:
            return
        try:
            if isinstance(events, (list, tuple)):
                packet = events
            else:
                packet = (events,)
            damage = 0
            for event in packet:
                damage += self._damageFromFeedbackOne(event)
            self._recordPlayerDamage(damage)
        except Exception as e:
            logger.error('[MainGun] feedback failed: %s', e)

    def _attachFeedback(self):
        try:
            return self._attachTrackerEvent(
                '_feedbackCtrl', '_feedbackHooked', 'feedback',
                'onPlayerFeedbackReceived', self._onPlayerFeedbackReceived)
        except Exception as e:
            logger.error('[MainGun] feedback attach failed: %s', e)
            return False

    def _detachFeedback(self):
        self._detachTrackerEvent('_feedbackCtrl', '_feedbackHooked', 'onPlayerFeedbackReceived', self._onPlayerFeedbackReceived)

    def _attachVehicleFeedback(self):
        if _VEHICLE_HEALTH_EVENT is None:
            return False
        try:
            return self._attachTrackerEvent(
                '_vehicleFeedbackCtrl', '_vehicleFeedbackHooked', 'feedback',
                'onVehicleFeedbackReceived', self._onVehicleFeedbackReceived)
        except Exception as e:
            logger.error('[MainGun] vehicle feedback attach failed: %s', e)
            return False

    def _detachVehicleFeedback(self):
        self._detachTrackerEvent('_vehicleFeedbackCtrl', '_vehicleFeedbackHooked', 'onVehicleFeedbackReceived', self._onVehicleFeedbackReceived)

    def _attachEfficiency(self):
        if PERSONAL_EFFICIENCY_TYPE is None:
            return False
        try:
            if not self._attachTrackerEvent(
                    '_efficiencyCtrl', '_efficiencyHooked', 'personalEfficiencyCtrl',
                    'onTotalEfficiencyUpdated', self._onTotalEfficiencyUpdated,
                    'getTotalEfficiency'):
                return False
            self._onTotalEfficiencyUpdated()
            return True
        except Exception as e:
            logger.error('[MainGun] efficiency attach failed: %s', e)
            return False

    def _detachEfficiency(self):
        self._detachTrackerEvent('_efficiencyCtrl', '_efficiencyHooked', 'onTotalEfficiencyUpdated', self._onTotalEfficiencyUpdated)

    def _sharedGuiSessionProvider(self):
        player = BigWorld.player()
        provider = getattr(player, 'guiSessionProvider', None)
        return getattr(provider, 'shared', None) if provider is not None else None

    def _attachTrackerEvent(self, ctrlAttr, hookedAttr, sharedName, eventName, handler, requiredMethod=None):
        shared = self._sharedGuiSessionProvider()
        ctrl = getattr(shared, sharedName, None) if shared is not None else None
        if ctrl is None or (requiredMethod and not hasattr(ctrl, requiredMethod)):
            return False
        if getattr(self, ctrlAttr) is ctrl and getattr(self, hookedAttr):
            return True
        self._detachTrackerEvent(ctrlAttr, hookedAttr, eventName, handler)
        event = getattr(ctrl, eventName, None)
        if event is None:
            return False
        event += handler
        setattr(self, ctrlAttr, ctrl)
        setattr(self, hookedAttr, True)
        return True

    def _detachTrackerEvent(self, ctrlAttr, hookedAttr, eventName, handler):
        ctrl = getattr(self, ctrlAttr)
        if ctrl is not None and getattr(self, hookedAttr):
            try:
                event = getattr(ctrl, eventName, None)
                if event is not None:
                    event -= handler
            except Exception:
                pass
        setattr(self, ctrlAttr, None)
        setattr(self, hookedAttr, False)

    def _onTotalEfficiencyUpdated(self, *args, **kwargs):
        if not self._started or self._efficiencyCtrl is None:
            return
        try:
            total = int(self._efficiencyCtrl.getTotalEfficiency(PERSONAL_EFFICIENCY_TYPE.DAMAGE) or 0)
        except Exception as e:
            logger.error('[MainGun] efficiency read failed: %s', e)
            return
        self._efficiencyDamage = max(0, total)
        self._syncCurrentDamage()

    def _attachArenaEvents(self):
        try:
            arena = getattr(BigWorld.player(), 'arena', None)
            if arena is None:
                return False
            if self._arena is not None and self._arena is not arena:
                self._detachArenaEvents()
            self._arena = arena
            if not self._healthHooked:
                healthEvent = getattr(arena, 'onVehicleHealthChanged', None)
                if healthEvent is not None:
                    healthEvent += self._onVehicleHealthChanged
                    self._healthHooked = True
            if not self._killHooked:
                killEvent = getattr(arena, 'onVehicleKilled', None)
                if killEvent is not None:
                    killEvent += self._onVehicleKilled
                    self._killHooked = True
            if not self._vehicleListHooked:
                self._subscribeVehicleListEvents(arena)
            return self._healthHooked and self._killHooked and self._vehicleListHooked
        except Exception as e:
            logger.error('[MainGun] arena events attach failed: %s', e)
            return False

    def _detachArenaEvents(self):
        if self._arena is not None:
            if self._healthHooked:
                try:
                    event = getattr(self._arena, 'onVehicleHealthChanged', None)
                    if event is not None:
                        event -= self._onVehicleHealthChanged
                except Exception:
                    pass
            if self._killHooked:
                try:
                    event = getattr(self._arena, 'onVehicleKilled', None)
                    if event is not None:
                        event -= self._onVehicleKilled
                except Exception:
                    pass
            for eventName, handler in self._vehicleListEvents:
                try:
                    event = getattr(self._arena, eventName, None)
                    if event is not None:
                        event -= handler
                except Exception:
                    pass
        self._arena = None
        self._healthHooked = False
        self._killHooked = False
        self._vehicleListHooked = False
        self._vehicleListEvents = []

    def _subscribeVehicleListEvents(self, arena):
        events = (('onNewVehicleListReceived', self._onVehicleListChanged),
                  ('onVehicleAdded', self._onVehicleAdded),
                  ('onVehicleUpdated', self._onVehicleAdded))
        for eventName, handler in events:
            if (eventName, handler) in self._vehicleListEvents:
                continue
            event = getattr(arena, eventName, None)
            if event is not None:
                try:
                    event += handler
                    self._vehicleListEvents.append((eventName, handler))
                except Exception as e:
                    logger.error('[MainGun] arena %s attach failed: %s', eventName, e)
        self._vehicleListHooked = len(self._vehicleListEvents) == len(events)

    def _onVehicleListChanged(self, *args):
        if not self._started:
            return
        try:
            self._syncHealthMap()
            totalEnemiesHP, complete = self._calcTotalEnemiesHP()
            if totalEnemiesHP > 0 and (totalEnemiesHP > self._totalEnemiesHP or
                                       (complete and totalEnemiesHP != self._totalEnemiesHP)):
                self._totalEnemiesHP = totalEnemiesHP
                self._baseNeed = self._computeNeed(totalEnemiesHP)
                self._updateGunScore()
            self._invalidate()
        except Exception as e:
            logger.error('[MainGun] vehicle list sync failed: %s', e)

    def _onVehicleAdded(self, vehicleID=None, *args):
        self._onVehicleListChanged()

    def _onVehicleKilled(self, targetID, *args, **kwargs):
        try:
            if not self._started:
                return
            targetKey = _toInt(targetID)
            if targetKey is None:
                return
            if self._playerVehicleID is not None and self._sameVehicle(targetKey, self._playerVehicleID):
                if not self._playerDead:
                    self._playerDead = True
                    logger.info('[MainGun] player vehicle killed')
            oldHP = self._healthMap.get(targetKey)
            if oldHP is None or oldHP > 0:
                if oldHP:
                    self._preKillHP[targetKey] = oldHP
                self._healthMap[targetKey] = 0
            self._recalcEnemiesHP()
            self._invalidate()
        except Exception as e:
            logger.error('[MainGun] kill event failed: %s', e)


    def _isTeamDamageLeader(self):
        return self._current >= self._topCompetitorValue

    def _invalidate(self):
        if not self._started:
            return
        self._stateDirty = True
        if self._publishCallbackID is None:
            self._publishCallbackID = _scheduleWeak(
                self, 0.0, '_flushState', self._session)

    def _flushState(self):
        self._publishCallbackID = None
        if not self._started or not self._stateDirty:
            return
        self._stateDirty = False
        self._publishState()

    def _publishState(self):
        self._stateDirty = False
        current = int(self._current)
        need = int(self._need)
        remaining = max(0, need - current)
        thresholdReached = self._baseNeed > 0 and current >= int(self._baseNeed)
        leader = self._isTeamDamageLeader()
        failed = self._isFailed()
        obtained = bool(thresholdReached and leader and not self._allyShot)
        incomplete = self._isDataIncomplete()
        snapshot = (
            current,
            need,
            bool(thresholdReached),
            bool(leader),
            bool(obtained),
            bool(self._playerDead),
            bool(failed),
            bool(incomplete)
        )
        if snapshot == self._lastPublished:
            return
        self._lastPublished = snapshot
        self._panel.updateState({
            'remaining': int(remaining),
            'thresholdReached': bool(thresholdReached),
            'leader': bool(leader),
            'mainGunObtained': bool(obtained),
            'dataIncomplete': bool(incomplete),
            'playerDead': bool(self._playerDead),
            'failed': bool(failed)
        })


g_tracker = None
_playerEventsBound = False


def _onAvatarReady(*args, **kwargs):
    try:
        if g_tracker is not None:
            g_tracker.start()
    except Exception as e:
        logger.error('[MainGun] start failed: %s', e)


def _onAvatarBecomeNonPlayer(*args, **kwargs):
    try:
        if g_tracker is not None:
            g_tracker.stop()
    except Exception:
        pass


def initialize(panel):
    global g_tracker
    global _playerEventsBound
    if g_tracker is None:
        g_tracker = DamageTracker(panel)
    if _playerEventsBound:
        return
    g_playerEvents.onAvatarReady += _onAvatarReady
    g_playerEvents.onAvatarBecomeNonPlayer += _onAvatarBecomeNonPlayer
    g_playerEvents.onAccountShowGUI += _onAvatarBecomeNonPlayer
    g_playerEvents.onAccountBecomeNonPlayer += _onAvatarBecomeNonPlayer
    g_playerEvents.onDisconnected += _onAvatarBecomeNonPlayer
    _playerEventsBound = True
    logger.info('[MainGun] tracker initialized (player events)')


def finalize():
    global g_tracker
    global _playerEventsBound
    if _playerEventsBound:
        try:
            g_playerEvents.onAvatarReady -= _onAvatarReady
            g_playerEvents.onAvatarBecomeNonPlayer -= _onAvatarBecomeNonPlayer
            g_playerEvents.onAccountShowGUI -= _onAvatarBecomeNonPlayer
            g_playerEvents.onAccountBecomeNonPlayer -= _onAvatarBecomeNonPlayer
            g_playerEvents.onDisconnected -= _onAvatarBecomeNonPlayer
        except Exception:
            pass
        _playerEventsBound = False
    try:
        if g_tracker is not None:
            g_tracker.destroy()
    except Exception:
        pass
    g_tracker = None
