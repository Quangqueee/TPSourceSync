from __future__ import annotations

import sys
from pathlib import Path


def resource_path(rel_path: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / rel_path


APP_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #f4f5f7;
    color: #1f2937;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}

QWidget#HeaderBar {
    background-color: #ffffff;
    border-bottom: 1px solid #e5e7eb;
}

QLabel#AppTitle {
    font-size: 17px;
    font-weight: 700;
    color: #111827;
}

QLabel#AppSubtitle {
    font-size: 11px;
    color: #6b7280;
}

QFrame.Card {
    background-color: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 10px;
}

QFrame.KpiCard {
    background-color: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 10px;
}

QLabel.SectionTitle {
    font-size: 13px;
    font-weight: 700;
    color: #111827;
}

QLabel.Muted {
    color: #6b7280;
    font-size: 12px;
}

QLabel.PillOk {
    background-color: #ecfdf5;
    color: #047857;
    border: 1px solid #a7f3d0;
    border-radius: 11px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}

QLabel.PillWarn {
    background-color: #fffbeb;
    color: #b45309;
    border: 1px solid #fde68a;
    border-radius: 11px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}

QLabel.PillErr {
    background-color: #fef2f2;
    color: #b91c1c;
    border: 1px solid #fecaca;
    border-radius: 11px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}

QLabel.PillNeutral {
    background-color: #f3f4f6;
    color: #374151;
    border: 1px solid #d1d5db;
    border-radius: 11px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}

QTabWidget::pane {
    border: none;
    background-color: #f4f5f7;
    padding-top: 8px;
}

QTabBar::tab {
    background-color: #ffffff;
    color: #4b5563;
    border: 1px solid #e5e7eb;
    border-bottom: none;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    padding: 9px 13px;
    margin-right: 4px;
    font-weight: 600;
    font-size: 13px;
}

QTabBar::tab:selected {
    background-color: #ffffff;
    color: #9c7914;
    border: 1px solid #cda533;
    border-bottom: 2px solid #cda533;
}

QTabBar::tab:hover:!selected {
    background-color: #f9fafb;
    color: #111827;
}

QPushButton {
    background-color: #ffffff;
    color: #1f2937;
    border: 1px solid #d1d5db;
    border-radius: 7px;
    padding: 6px 13px;
    font-weight: 600;
    font-size: 12px;
}

QPushButton:hover {
    background-color: #f9fafb;
    border-color: #9ca3af;
}

QPushButton:disabled {
    background-color: #f3f4f6;
    color: #9ca3af;
    border-color: #e5e7eb;
}

QPushButton#PrimaryBtn {
    background-color: #cda533;
    color: #ffffff;
    border: 1px solid #b89228;
    padding: 9px 13px;
    font-size: 13px;
    font-weight: 700;
}

QPushButton#PrimaryBtn:hover {
    background-color: #b89228;
}

QPushButton#PrimaryBtn:disabled {
    background-color: #e5d5a1;
    border-color: #e5d5a1;
    color: #ffffff;
}

QPushButton#DangerBtn {
    background-color: #dc2626;
    color: #ffffff;
    border: 1px solid #b91c1c;
}

QPushButton#DangerBtn:hover {
    background-color: #b91c1c;
}

QPushButton#DangerOutlineBtn {
    background-color: #fef2f2;
    color: #b91c1c;
    border: 1px solid #fca5a5;
}

QPushButton#DangerOutlineBtn:hover {
    background-color: #fee2e2;
}

QPushButton#WarnOutlineBtn {
    background-color: #fffbeb;
    color: #b45309;
    border: 1px solid #fcd34d;
}

QPushButton#WarnOutlineBtn:hover {
    background-color: #fef3c7;
}

QPushButton.DistrictChip {
    background-color: #f9fafb;
    color: #374151;
    border: 1px solid #d1d5db;
    border-radius: 14px;
    padding: 4px 10px;
    font-size: 11px;
    font-weight: 500;
}

QPushButton.DistrictChip:checked {
    background-color: #fef3c7;
    color: #92400e;
    border: 1px solid #cda533;
    font-weight: 700;
}

QPushButton.QuickDateBtn {
    background-color: #f3f4f6;
    color: #374151;
    border: 1px solid #e5e7eb;
    border-radius: 5px;
    padding: 3px 8px;
    font-size: 11px;
    font-weight: 500;
}

QPushButton.QuickDateBtn:hover {
    background-color: #fef3c7;
    border-color: #cda533;
    color: #92400e;
}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateEdit {
    background-color: #ffffff;
    color: #111827;
    border: 1px solid #d1d5db;
    border-radius: 6px;
    padding: 5px 9px;
    min-height: 22px;
}

QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QDateEdit:focus {
    border: 1.5px solid #cda533;
}

QProgressBar {
    border: 1px solid #e5e7eb;
    border-radius: 6px;
    background-color: #f3f4f6;
    text-align: center;
    font-size: 11px;
    font-weight: 600;
    color: #1f2937;
    min-height: 18px;
}

QProgressBar::chunk {
    background-color: #cda533;
    border-radius: 5px;
}

QTableWidget {
    background-color: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 8px;
    gridline-color: #f3f4f6;
    selection-background-color: #fef3c7;
    selection-color: #111827;
    alternate-background-color: #fafafa;
}

QTableWidget::indicator {
    width: 16px;
    height: 16px;
    border: 1.5px solid #9ca3af;
    border-radius: 4px;
    background-color: #ffffff;
}

QTableWidget::indicator:checked {
    background-color: #2563eb;
    border-color: #1d4ed8;
}

QHeaderView::section {
    background-color: #f9fafb;
    color: #374151;
    font-weight: 700;
    font-size: 12px;
    padding: 7px 8px;
    border: none;
    border-bottom: 1px solid #e5e7eb;
    border-right: 1px solid #f3f4f6;
}

QPlainTextEdit#LogConsole {
    background-color: #0f172a;
    color: #e2e8f0;
    border: 1px solid #1e293b;
    border-radius: 8px;
    font-family: "Cascadia Code", "Consolas", monospace;
    font-size: 11.5px;
    padding: 6px;
}

QTextEdit#LogView {
    background-color: #0f172a;
    color: #e2e8f0;
    border: 1px solid #1e293b;
    border-radius: 8px;
    font-family: "Cascadia Code", "Consolas", monospace;
    font-size: 11.5px;
    padding: 6px;
}

QScrollArea {
    border: none;
    background: transparent;
}

QStatusBar {
    background-color: #ffffff;
    border-top: 1px solid #e5e7eb;
    color: #4b5563;
    font-size: 12px;
}
"""
