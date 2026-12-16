from __future__ import annotations

import sys
import traceback

from PyQt6.QtWidgets import QApplication, QMessageBox

from ui.main_window import MainWindow
from ui.theme import APP_STYLESHEET


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("TPSourceSync")
    app.setOrganizationName("HanoiResidences")
    app.setStyleSheet(APP_STYLESHEET)

    def handle_exception(exc_type, exc_value, exc_tb) -> None:
        err_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        QMessageBox.critical(
            None,
            "Lỗi không mong muốn",
            f"Đã xảy ra lỗi:\n{exc_value}\n\nChi tiết:\n{err_text[-800:]}",
        )

    sys.excepthook = handle_exception

    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
