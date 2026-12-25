"""SPH（Silver Palace Helper）的入口。双击打开窗口；带 -t 一条龙 启动时自动开始，给 AUTO-MAS 这类工具用。"""
import ctypes
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / 'runtime'


def prepare() -> None:
    """没有控制台时（pythonw），把输出写进文件，出错才查得到。"""
    os.chdir(ROOT)
    RUNTIME.mkdir(exist_ok=True)
    if sys.stdout is None or Path(sys.executable).name.lower() == 'pythonw.exe':
        sys.stdout = sys.stderr = open(RUNTIME / 'assistant.log', 'a', encoding='utf-8', buffering=1)
    if sys.platform == 'win32':
        # 任务栏上用自己的图标，不和 Python 归在一起
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('SPH.SilverPalaceHelper')


def self_test(app, window) -> None:
    """打包以后用：窗口搭得起来，中文认得出来。不碰游戏，也不听快捷键。"""
    import numpy as np
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QFont, QImage, QPainter

    from sph.reading import Reader

    window.setAttribute(Qt.WA_DontShowOnScreen)
    window.show()
    app.processEvents()
    if window.grab().isNull():
        raise RuntimeError('窗口没有画出来')
    image = QImage(1280, 720, QImage.Format_BGR888)
    image.fill(QColor('black'))
    painter = QPainter(image)
    painter.setFont(QFont('Microsoft YaHei UI', 32))
    painter.setPen(QColor('white'))
    painter.drawText(100, 200, '白银之城助手')
    painter.end()
    pixels = np.frombuffer(image.constBits(), np.uint8).reshape(720, image.bytesPerLine())[:, :3840].reshape(720, 1280, 3)
    if not any('白银之城' in word.text for word in Reader()(pixels.copy())):
        raise RuntimeError('中文没有认出来')
    print('SPH 自检通过', window.windowTitle(), flush=True)


def main(argv: list[str]) -> int:
    prepare()
    from PySide6.QtCore import QLockFile
    from PySide6.QtWidgets import QApplication, QMessageBox

    import dragon
    app = QApplication(argv)
    lock = QLockFile(str(RUNTIME / 'app.lock'))
    lock.setStaleLockTime(0)
    if not lock.tryLock(50):
        if '--self-test' in argv:
            return 2
        if dragon.unattended(argv):
            return dragon.refuse('SPH 已经在运行')
        QMessageBox.information(None, 'SPH', 'SPH 已经在运行，请在任务栏切换到它。')
        return 0
    try:
        from dragon.window import MainWindow
        window = MainWindow(icon=str(ROOT / 'icons' / 'sph.ico'))
        if '--self-test' in argv:
            try:
                self_test(app, window)
            finally:
                window.close()
            return 0
        window.show()
        dragon.boot(window, argv)
        return app.exec()
    finally:
        lock.unlock()


if __name__ == '__main__':
    sys.exit(main(sys.argv))
