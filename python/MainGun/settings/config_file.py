import json
import os

import BigWorld

from ..utils import logger

try:
    _prefsFilePath = BigWorld.wg_getPreferencesFilePath()
except AttributeError:
    _prefsFilePath = BigWorld.getPreferencesFilePath()

_CACHE_DIR = os.path.normpath(os.path.join(os.path.dirname(_prefsFilePath), 'mods', 'maingun'))
_POS_FILE = os.path.join(_CACHE_DIR, 'pos.dat')
_BACKUP_FILE = _POS_FILE + '.bak'
_TEMP_FILE = _POS_FILE + '.tmp'

_POS_VERSION = 1

DEFAULT_CONFIG = {'panelOffset': [300, 30], 'displayMode': 1}


class ConfigFile(object):

    def __init__(self):
        self.panelOffset = list(DEFAULT_CONFIG['panelOffset'])
        self.displayMode = DEFAULT_CONFIG['displayMode']
        self._loaded = False

    def path(self):
        return _POS_FILE

    def load(self):
        if self._loaded:
            return True
        self._loaded = True
        try:
            # A leftover backup means the last replace did not finish: use it.
            path = _POS_FILE if os.path.isfile(_POS_FILE) else _BACKUP_FILE
            if not os.path.isfile(path):
                return True
            with open(path, 'rb') as fh:
                raw = fh.read()
            if not raw:
                return True
            data = json.loads(raw)
            if not isinstance(data, dict) or int(data.get('version', 0)) != _POS_VERSION:
                return True
            offset = data.get('panelOffset', DEFAULT_CONFIG['panelOffset'])
            self.panelOffset = [int(offset[0]), int(offset[1])]
            displayMode = int(data.get('displayMode', DEFAULT_CONFIG['displayMode']))
            self.displayMode = displayMode if displayMode in (1, 2) else DEFAULT_CONFIG['displayMode']
            return True
        except Exception as e:
            logger.error('[ConfigFile] load failed: %s', e)
            self.panelOffset = list(DEFAULT_CONFIG['panelOffset'])
            self.displayMode = DEFAULT_CONFIG['displayMode']
            return False

    def save(self):
        """Writes pos.dat; the previous good copy is kept until the new one is in place."""
        movedToBackup = False
        try:
            if not os.path.isdir(_CACHE_DIR):
                os.makedirs(_CACHE_DIR)
            data = {
                'version': _POS_VERSION,
                'panelOffset': [int(self.panelOffset[0]), int(self.panelOffset[1])],
                'displayMode': int(self.displayMode)
            }
            with open(_TEMP_FILE, 'wb') as fh:
                fh.write(json.dumps(data))
                fh.flush()
                os.fsync(fh.fileno())
            # os.rename cannot replace an existing file on Windows (Python 2.7).
            if os.path.isfile(_POS_FILE):
                if os.path.isfile(_BACKUP_FILE):
                    os.remove(_BACKUP_FILE)
                os.rename(_POS_FILE, _BACKUP_FILE)
                movedToBackup = True
            os.rename(_TEMP_FILE, _POS_FILE)
        except Exception as e:
            if movedToBackup and not os.path.isfile(_POS_FILE):
                try:
                    os.rename(_BACKUP_FILE, _POS_FILE)
                except Exception:
                    pass
            try:
                if os.path.exists(_TEMP_FILE):
                    os.remove(_TEMP_FILE)
            except Exception:
                pass
            logger.error('[ConfigFile] save failed: %s', e)
            return False
        try:
            if os.path.isfile(_BACKUP_FILE):
                os.remove(_BACKUP_FILE)
        except Exception:
            pass
        return True


g_configFile = ConfigFile()
g_configFile.load()
