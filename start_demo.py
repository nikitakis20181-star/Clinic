"""Создаёт отдельное окружение, ставит библиотеки и запускает демо (или тесты)."""
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if sys.version_info < (3, 12):
    sys.exit("Нужен Python 3.12 или новее: https://www.python.org/downloads/")

env = ROOT / ".venv"
python = env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
if not python.exists():
    print("Первый запуск: создаю окружение...")
    venv.create(env, with_pip=True)
print("Проверяю библиотеки (в первый раз нужен интернет, несколько минут)...")
subprocess.check_call([str(python), "-m", "pip", "install", "-q", "-r",
                       str(ROOT / "requirements.txt"), "pytest"])
command = ["-m", "pytest", "-q"] if "test" in sys.argv[1:] else [str(ROOT / "demo.py")]
try:
    sys.exit(subprocess.call([str(python), *command], cwd=ROOT))
except KeyboardInterrupt:
    pass
