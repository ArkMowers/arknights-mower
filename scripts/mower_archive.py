"""Select the shared module archive before PyInstaller installs its importer."""

import os
import sys

sys._pyinstaller_pyz = os.path.join(sys._MEIPASS, "mower.pyz")
